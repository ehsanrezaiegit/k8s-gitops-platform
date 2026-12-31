"""Stage pinned observer images through Docker when kind cannot reach Docker Hub."""
import json
import re
import subprocess
import tempfile
import time

from . import exporter

NODE = "gitops-lab-control-plane"
IMAGES = {"prom/prometheus", "prom/blackbox-exporter"}
PIN = re.compile(r"^( +)image: (prom/[a-z-]+):[\w.-]+@(sha256:[0-9a-f]{64})$", re.M)


def available(ref):
    result = subprocess.run(
        ["docker", "exec", NODE, "crictl", "inspecti", "-o", "json", ref],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode:
        return False
    return ref in json.loads(result.stdout)["status"].get("repoDigests", [])


def imported_ref(output, repo):
    # ctr --local reports the descriptors actually imported from this archive.
    pattern = rf"unpacking {re.escape(repo)}@(sha256:[0-9a-f]{{64}}) \(\1\)"
    digests = set(re.findall(pattern, output))
    if len(digests) != 1:
        raise RuntimeError(f"Expected one imported digest for {repo}. Output: {output[-800:]}")
    return f"{repo}@{digests.pop()}"


def stage(name, digest):
    repo = f"docker.io/{name}"
    source = f"{repo}@{digest}"
    if available(source):
        print(f"Already present in kind: {source}")
        return source

    print(f"Checking pinned host image {source}")
    inspect = subprocess.run(["docker", "image", "inspect", source],
                             capture_output=True, timeout=45)
    if inspect.returncode and name == "prom/blackbox-exporter":
        source = exporter.build(digest)
        repo = exporter.LOCAL_REPO
    elif inspect.returncode:
        subprocess.run(["docker", "pull", source], check=True, timeout=600)

    # Export one native platform. Docker may emit a platform manifest instead
    # of the remote multi-architecture index, so never guess the local digest.
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["docker", "image", "save", "--platform=linux/amd64", source],
                       stdout=archive, check=True, timeout=300)
        archive.seek(0)
        output = subprocess.check_output(
            ["docker", "exec", "-i", NODE, "ctr", "-n", "k8s.io", "images", "import",
             "--local", "--digests", f"--base-name={repo}", "-"],
            stdin=archive, text=True, timeout=300,
        )
    ref = imported_ref(output, repo)
    for _ in range(10):
        if available(ref):
            print(f"Verified in kind: {ref}")
            return ref
        time.sleep(1)
    raise RuntimeError(f"The node runtime cannot resolve {ref}. No drill namespace created.")


def prepare(manifest):
    nodes = subprocess.check_output(["kind", "get", "nodes", "--name", "gitops-lab"],
                                    text=True, timeout=30).split()
    if nodes != [NODE]:
        raise RuntimeError("Cached mode requires a single-node gitops-lab cluster")
    platform = subprocess.check_output(["docker", "exec", NODE, "uname", "-m"],
                                       text=True, timeout=15).strip()
    if platform != "x86_64":
        raise RuntimeError("Cached mode currently supports linux/amd64 only")
    pins = PIN.findall(manifest)
    if len(pins) != 2 or {name for _, name, _ in pins} != IMAGES:
        raise RuntimeError("Expected both observer images pinned by SHA-256")

    def rewrite(match):
        indent, name, digest = match.groups()
        ref = stage(name, digest)
        return f"{indent}image: {ref}\n{indent}imagePullPolicy: Never"

    return PIN.sub(rewrite, manifest)
