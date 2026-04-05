import sys
import os
import zlib
import hashlib


# ─── Git Object Helpers ───────────────────────────────────────────────────────

def object_path(sha: str) -> str:
    """
    Git stores objects under .git/objects/<first-2-chars>/<remaining-38-chars>.
    e.g. sha = "f8a7f3d6..." → ".git/objects/f8/a7f3d6..."
    """
    return f".git/objects/{sha[:2]}/{sha[2:]}"


def read_object(sha: str) -> tuple[str, bytes]:
    """
    Read and decompress a git object, returning (type, content).

    Every git object file is zlib-compressed. After decompression the raw
    bytes look like:
        "<type> <size>\x00<content>"
    e.g. "blob 11\x00hello world"

    We split on the null byte to separate the header from the content.
    """
    path = object_path(sha)

    with open(path, "rb") as f:
        compressed = f.read()

    raw = zlib.decompress(compressed)

    # Split header from content on the null byte
    null_idx = raw.index(b"\x00")
    header  = raw[:null_idx].decode()   # e.g. "blob 11"
    content = raw[null_idx + 1:]        # actual file bytes

    obj_type, _size = header.split(" ")
    return obj_type, content


# ─── Command Handlers ─────────────────────────────────────────────────────────

def cmd_init():
    """
    Initialise a bare-minimum .git directory:
        .git/
        .git/objects/   ← where git stores compressed file snapshots
        .git/refs/      ← where branches/tags are tracked
        .git/HEAD       ← points to the current branch
    """
    os.mkdir(".git")
    os.mkdir(".git/objects")
    os.mkdir(".git/refs")

    with open(".git/HEAD", "w") as f:
        f.write("ref: refs/heads/main\n")

    print("Initialized git directory")


def write_object(obj_type: str, content: bytes) -> str:
    """
    Store a git object and return its SHA-1 hash.

    Git builds the raw bytes as:
        "<type> <size>\x00<content>"
    e.g. "blob 11\x00hello world"

    Then:
    1. SHA-1 hash the raw bytes → this becomes the object's name (40-char hex)
    2. zlib-compress the raw bytes
    3. Write compressed bytes to .git/objects/<sha[:2]>/<sha[2:]>
    """
    header = f"{obj_type} {len(content)}\x00".encode()
    raw    = header + content

    sha = hashlib.sha1(raw).hexdigest()

    path = object_path(sha)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    with open(path, "wb") as f:
        f.write(zlib.compress(raw))

    return sha


def cmd_hash_object(flag: str, filepath: str):
    """
    git hash-object: compute (and optionally store) a blob object.

    -w  write the object into .git/objects in addition to printing the sha
    """
    with open(filepath, "rb") as f:
        content = f.read()

    if flag == "-w":
        sha = write_object("blob", content)
    else:
        # Compute hash without writing
        header = f"blob {len(content)}\x00".encode()
        sha = hashlib.sha1(header + content).hexdigest()

    print(sha)


def read_tree(sha: str) -> list[dict]:
    """
    Parse a tree object and return a list of entries.

    After zlib-decompression, a tree object looks like:
        tree <size>\0<mode> <name>\0<20-byte-sha><mode> <name>\0<20-byte-sha>...

    Each entry:
        <mode> <name>\0<20_byte_sha>
        - mode  : "100644" (blob) or "040000" (tree/dir)
        - name  : filename or dirname (no slashes)
        - \0    : null byte separator
        - sha   : raw 20 bytes (not hex!) — we convert with .hex()
    """
    _obj_type, data = read_object(sha)

    entries = []
    i = 0
    while i < len(data):
        # Read "<mode> <name>" up to the null byte
        null_idx = data.index(b"\x00", i)
        mode_name = data[i:null_idx].decode()
        mode, name = mode_name.split(" ", 1)

        # The next 20 bytes are the binary SHA-1
        sha_bytes = data[null_idx + 1 : null_idx + 21]
        entry_sha = sha_bytes.hex()

        entries.append({"mode": mode, "name": name, "sha": entry_sha})
        i = null_idx + 21  # move past null + 20-byte sha

    return entries


def cmd_ls_tree(flag: str, sha: str):
    """
    git ls-tree: list the contents of a tree object.

    --name-only  print only file/dir names (alphabetical, as stored by git)
    """
    entries = read_tree(sha)

    for entry in entries:
        if flag == "--name-only":
            print(entry["name"])
        else:
            # Full format: "<mode> <type> <sha>\t<name>"
            obj_type = "tree" if entry["mode"] == "40000" else "blob"
            print(f"{entry['mode']} {obj_type} {entry['sha']}\t{entry['name']}")


def cmd_cat_file(flag: str, sha: str):
    """
    git cat-file: inspect a stored git object.

    -p  pretty-print the object's content to stdout
    """
    _obj_type, content = read_object(sha)

    if flag == "-p":
        sys.stdout.buffer.write(content)


# ─── Entry Point ──────────────────────────────────────────────────────────────

def main():
    print("Logs from your program will appear here!", file=sys.stderr)

    command = sys.argv[1]

    if command == "init":
        cmd_init()
    elif command == "cat-file":
        flag = sys.argv[2]
        sha  = sys.argv[3]
        cmd_cat_file(flag, sha)
    elif command == "ls-tree":
        flag = sys.argv[2]
        sha  = sys.argv[3]
        cmd_ls_tree(flag, sha)
    elif command == "hash-object":
        flag     = sys.argv[2]
        filepath = sys.argv[3]
        cmd_hash_object(flag, filepath)
    else:
        raise RuntimeError(f"Unknown command #{command}")


if __name__ == "__main__":
    main()
