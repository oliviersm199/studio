"""Studio's Modal sandbox driver, run with the Python of the `modal` CLI.

    python studio_modal.py <command> '<json args>'   -> JSON on stdout, {"error": "..."} and exit 1 on failure

Studio ids are sandbox names ("modal-…"), so an id survives stop/resume: stop snapshots the filesystem into
the studio-sandboxes Dict and terminates the sandbox; resume starts a new one from that snapshot.
"""
import json, os, subprocess, sys, uuid

import modal

APP = "studio-sandboxes"
HOME = "/home/user"
MAX_LIFETIME = 24 * 3600
SIZES = {"small": (2, 4096), "default": (4, 8192), "large": (8, 16384), "xlarge": (16, 32768)}
IMAGE = (modal.Image.debian_slim()
         .apt_install("git", "curl", "ca-certificates", "build-essential", "procps")
         .run_commands(f"mkdir -p {HOME}"))


def main():
    cmd, args = sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    try:
        print(json.dumps(COMMANDS[cmd](**args)))
    except Exception as e:
        print(json.dumps({"error": str(e) or type(e).__name__}))
        sys.exit(1)


def list_():
    running = [{"id": t["studio"], "state": "running", "type": t.get("size")}
               for t in (sb.get_tags() for sb in modal.Sandbox.list(app_id=app().app_id)) if "studio" in t]
    stopped = [{"id": k, "state": "stopped", "type": v.get("size")} for k, v in snapshots().items()]
    return {"sandboxes": running + stopped}


def create(type=None, ttl_minutes=None):
    return start(f"modal-{uuid.uuid4().hex[:8]}", type or "small", IMAGE, ttl_minutes)


def exec_(id, command, cwd=None, timeout=0, background=False):
    sb = running(id)
    workdir = cwd if (cwd or "").startswith("/") else os.path.join(HOME, cwd or "")
    if background:
        log = f"/tmp/studio-{uuid.uuid4().hex[:8]}.log"
        command = f"mkdir -p {q(workdir)} && cd {q(workdir)} && nohup bash -lc {q(command)} > {log} 2>&1 & echo $!"
        p = sb.exec("bash", "-c", command)
        return {"pid": int(p.stdout.read().strip()), "log": log}
    p = sb.exec("bash", "-lc", f"mkdir -p {q(workdir)} && cd {q(workdir)} && {command}", timeout=timeout or None)
    out, err = p.stdout.read(), p.stderr.read()
    return {"stdout": out[-200_000:], "stderr": err[-50_000:], "exitCode": p.wait()}


def push(id, dir, to=None):
    dest = to or f"{HOME}/{os.path.basename(dir.rstrip('/'))}"
    tgz = tarball(dir)
    p = running(id).exec("bash", "-c", f"mkdir -p {q(dest)} && tar xzf - -C {q(dest)}", text=False)
    for i in range(0, len(tgz), 1 << 20):
        p.stdin.write(tgz[i:i + (1 << 20)])
        p.stdin.drain()
    p.stdin.write_eof()
    p.stdin.drain()
    if p.wait() != 0:
        raise RuntimeError(p.stderr.read().decode(errors="replace") or "upload failed")
    return {"ok": True, "to": dest, "bytes": len(tgz)}


def url(id, port, public=False):
    creds = running(id).create_connect_token(port=port)
    return {"url": f"{creds.url}/?_modal_connect_token={creds.token}",
            "note": "The link carries a 24 h access token (the proxy then sets a cookie), so treat it as a secret."}


def stop(id):
    sb = running(id)
    tags = sb.get_tags()
    image = sb.snapshot_filesystem(timeout=300)
    snapshots()[id] = {"image": image.object_id, "size": tags.get("size", "small"), "ttl": tags.get("ttl")}
    sb.terminate()
    return {"id": id, "state": "stopped"}


def resume(id):
    snap = snapshots().get(id)
    if snap is None:
        running(id)
        return {"id": id, "state": "running"}
    out = start(id, snap["size"], modal.Image.from_id(snap["image"]), int(snap["ttl"]) if snap.get("ttl") else None)
    snapshots().pop(id)
    return out


def delete(id):
    sb = find(id)
    if sb:
        sb.terminate()
    snapshots().pop(id, None)
    return {"id": id, "deleted": True}


def status():
    profile = modal.config._profile
    modal.App.lookup(APP, create_if_missing=True)
    return {"account": profile}


def shell(id):
    cli = os.path.join(os.path.dirname(sys.executable), "modal")
    os.execv(cli, [cli, "shell", running(id).object_id])


def start(name, size, image, ttl_minutes):
    cpu, memory = SIZES.get(size, SIZES["small"])
    tags = {"studio": name, "size": size, **({"ttl": str(ttl_minutes)} if ttl_minutes else {})}
    sb = modal.Sandbox.create("sleep", "infinity", app=app(), image=image, name=name, workdir=HOME,
                              cpu=cpu, memory=memory, timeout=MAX_LIFETIME,
                              idle_timeout=ttl_minutes * 60 if ttl_minutes else None)
    sb.set_tags(tags)
    return {"id": name, "state": "running", "type": size}


def running(id):
    sb = find(id)
    if sb is None:
        raise RuntimeError(f"{id} is stopped; resume it first" if id in snapshots() else f"no Modal sandbox {id}")
    return sb


def find(id):
    try:
        sb = modal.Sandbox.from_name(APP, id)
    except modal.exception.NotFoundError:
        return None
    return sb if sb.poll() is None else None


def app():
    return modal.App.lookup(APP, create_if_missing=True)


def snapshots():
    return modal.Dict.from_name(APP, create_if_missing=True)


def tarball(dir):
    script = ("git ls-files -co --exclude-standard -z | tar --null -T - -czf -"
              if os.path.exists(os.path.join(dir, ".git")) else "tar --exclude .git --exclude node_modules -czf - .")
    return subprocess.run(["bash", "-c", script], cwd=dir, capture_output=True, check=True).stdout


def q(s):
    return "'" + s.replace("'", "'\\''") + "'"


COMMANDS = {"list": list_, "create": create, "exec": exec_, "push": push, "url": url, "stop": stop,
            "resume": resume, "delete": delete, "status": status, "shell": shell}

if __name__ == "__main__":
    main()
