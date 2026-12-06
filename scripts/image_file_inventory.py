"""Stream the exact exported image inventory without extracting any filesystem entry."""
import hashlib
import json
import sys
import tarfile


def main():
    count = 0
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
        for member in archive:
            row = {"path": member.name, "type": member.type.decode("ascii"), "size": member.size,
                   "mode": member.mode, "link": member.linkname}
            if member.isfile():
                with archive.extractfile(member) as content:
                    row["sha256"] = hashlib.file_digest(content, "sha256").hexdigest()
            print(json.dumps(row, sort_keys=True))
            count += 1
    if count == 0:
        raise ValueError("empty filesystem inventory")


if __name__ == "__main__":
    main()
