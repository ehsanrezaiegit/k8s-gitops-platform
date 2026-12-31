"""Build the drill's HTTP prober from a checksum-pinned upstream Linux release."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

VERSION = "0.28.0"
ROOT = f"blackbox_exporter-{VERSION}.linux-amd64"
FILENAME = ROOT + ".tar.gz"
URL = f"https://github.com/prometheus/blackbox_exporter/releases/download/v{VERSION}/{FILENAME}"
SHA256 = "caf5d242fb1cf6d5cb678f3f799f22703d4fafea26b03dcbbd7e1f1825e06329"
# Revisit the release and checksum together when the upstream container pin changes.
CONTAINER_PIN = "sha256:e753ff9f3fc458d02cca5eddab5a77e1c175eee484a8925ac7d524f04366c2fc"
LOCAL_REPO = "localhost/checkout-drill/blackbox-exporter"


def verified(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != SHA256:
        raise SystemExit(f"Blackbox Exporter checksum mismatch at {path}. Build refused.")
    return path


def release():
    supplied = os.getenv("BLACKBOX_ARCHIVE")
    if supplied:
        return verified(Path(supplied).expanduser())
    cache = Path.home() / ".cache" / "checkout-drill"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = cache / FILENAME
    if not target.is_file():
        print(f"Downloading official release {URL}")
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            part = Path(tmp) / FILENAME
            try:
                subprocess.run(["curl", "-fsSL", "--proto", "=https", "--retry", "3",
                                "--retry-all-errors", "--connect-timeout", "20",
                                "--max-time", "180", "-o", str(part), URL], check=True)
            except subprocess.CalledProcessError:
                raise SystemExit(f"Download failed. Set BLACKBOX_ARCHIVE to a local copy of {FILENAME}.")
            verified(part).replace(target)
    return verified(target)


def build(pin):
    if pin != CONTAINER_PIN:
        raise SystemExit("Blackbox image pin changed. Review the matching release first.")
    archive = release()
    print(f"Verified Blackbox Exporter v{VERSION} release. Building from scratch.")
    with tempfile.TemporaryDirectory() as tmp:
        context = Path(tmp)
        with tarfile.open(archive, "r:gz") as bundle:
            for name in ("blackbox_exporter", "blackbox.yml", "LICENSE", "NOTICE"):
                member = bundle.getmember(f"{ROOT}/{name}")
                if not member.isfile():
                    raise SystemExit(f"Expected a regular release file: {name}")
                with bundle.extractfile(member) as src, (context / name).open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                (context / name).chmod(0o755 if name == "blackbox_exporter" else 0o644)
                os.utime(context / name, (member.mtime, member.mtime))
        dockerfile = Path(__file__).with_name("Dockerfile.blackbox")
        image_id = subprocess.check_output(
            ["docker", "build", "--quiet", "--network=none", "--pull=false",
             "--platform=linux/amd64", "-f", str(dockerfile), str(context)],
            text=True, timeout=300,
        ).strip()
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise SystemExit("Could not identify the local Blackbox image. Import refused.")
        return image_id
