"""All stored objects as one tar stream. Runs inside a container that reaches MinIO; scripts/backup.py starts it.

python scripts/objects.py dump > objects.tar
python scripts/objects.py load < objects.tar
python scripts/objects.py digests     # {"bucket/name": sha256}
"""

import hashlib
import json
import sys
import tarfile
from collections.abc import Iterator

from pyarrow import fs


def store() -> fs.S3FileSystem:
    from common.config import env

    return fs.S3FileSystem(
        access_key=env("S3_ACCESS_KEY"), secret_key=env("S3_SECRET_KEY"), endpoint_override=env("S3_ENDPOINT"),
        scheme="http", region="us-east-1", allow_bucket_creation=True, connect_timeout=5, request_timeout=60,
    )  # fmt: skip


def everything(s3: fs.S3FileSystem) -> Iterator[fs.FileInfo]:
    for bucket in s3.get_file_info(fs.FileSelector("")):
        for f in s3.get_file_info(fs.FileSelector(bucket.path, recursive=True)):
            if f.type == fs.FileType.File:
                yield f


def digests() -> int:
    s3, found = store(), {}
    for f in everything(s3):
        with s3.open_input_stream(f.path) as body:
            found[f.path] = hashlib.sha256(body.read()).hexdigest()
    print(json.dumps(found))
    return len(found)


def dump() -> int:
    s3, count = store(), 0
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        for f in everything(s3):
            entry = tarfile.TarInfo(f.path)
            entry.size, entry.mtime = f.size, int(f.mtime.timestamp())
            with s3.open_input_stream(f.path) as body:
                tar.addfile(entry, body)
            count += 1
    return count


def load() -> int:
    s3, count, buckets = store(), 0, set()
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as tar:
        for entry in tar:
            bucket = entry.name.split("/", 1)[0]
            if bucket not in buckets:
                s3.create_dir(bucket)
                buckets.add(bucket)
            body = tar.extractfile(entry)
            if body is None:
                continue
            with s3.open_output_stream(entry.name) as out:
                while part := body.read(1 << 20):
                    out.write(part)
            count += 1
    return count


if __name__ == "__main__":
    print({"dump": dump, "load": load, "digests": digests}[sys.argv[1]](), "objects", file=sys.stderr)
