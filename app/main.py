import sys
import os
import zlib
import hashlib
import time
import struct
import urllib.request
import ssl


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


def build_tree(directory: str) -> str:
    """
    Recursively snapshot a directory into git tree objects, returning the SHA.

    For each entry in the directory (sorted alphabetically):
      - If it's a file  → create a blob object, record mode "100644"
      - If it's a dir   → recurse, create a sub-tree, record mode "40000"

    Then pack all entries into a tree object body:
        <mode> <name>\0<20-byte-binary-sha>  (repeated, no separators)

    Finally write that as a "tree" object and return its SHA.

    Mode cheat-sheet:
        100644  regular file
        100755  executable file
        40000   directory (git omits the leading zero in the stored mode)
        120000  symbolic link
    """
    entries = []

    for name in sorted(os.listdir(directory)):
        if name == ".git":
            continue  # never include git's own metadata

        full_path = os.path.join(directory, name)

        if os.path.isfile(full_path):
            with open(full_path, "rb") as f:
                content = f.read()
            sha = write_object("blob", content)
            mode = "100644"

        elif os.path.isdir(full_path):
            sha = build_tree(full_path)   # recurse into sub-directory
            mode = "40000"

        else:
            continue  # skip symlinks, devices, etc. for now

        # Store sha as raw 20 bytes (not hex) — that's the tree wire format
        entries.append((mode, name, bytes.fromhex(sha)))

    # Build the tree body: concatenation of all entries
    body = b"".join(
        f"{mode} {name}\x00".encode() + sha_bytes
        for mode, name, sha_bytes in entries
    )

    return write_object("tree", body)


def cmd_write_tree():
    """
    git write-tree: snapshot the entire working directory as a tree object.

    Prints the 40-char SHA of the root tree object.
    We treat every file in the working directory as "staged".
    """
    sha = build_tree(".")
    print(sha)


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


def cmd_commit_tree(tree_sha: str, parent_sha: str | None, message: str) -> str:
    """
    git commit-tree: create a commit object pointing to a tree.

    A commit object (after decompression) looks like:
        commit <size>\0tree <tree_sha>\n
        parent <parent_sha>\n          ← omitted for the very first commit
        author <name> <email> <timestamp> <tz>\n
        committer <name> <email> <timestamp> <tz>\n
        \n
        <message>\n

    The SHAs here are 40-char hex (unlike tree entries which use 20 raw bytes).
    Timestamp is seconds since Unix epoch + timezone offset (e.g. "+0000").
    """
    author    = "Author <author@example.com>"
    timestamp = f"{int(time.time())} +0000"

    # Build the commit content line by line
    lines = []
    lines.append(f"tree {tree_sha}")
    if parent_sha:
        lines.append(f"parent {parent_sha}")
    lines.append(f"author {author} {timestamp}")
    lines.append(f"committer {author} {timestamp}")
    lines.append("")          # blank line separating metadata from message
    lines.append(message)

    content = "\n".join(lines) + "\n"

    sha = write_object("commit", content.encode())
    print(sha)
    return sha


# ─── Clone: Smart HTTP Protocol ───────────────────────────────────────────────

def pkt_line_read_all(data: bytes) -> list[bytes]:
    """
    Parse a stream of pkt-line encoded packets into a list of payloads.

    PKT-LINE format:
        "0000"          → flush packet (end of section), we return None sentinel
        "NNNN<data>"    → NNNN is 4-hex length INCLUDING the 4 length bytes
                          so actual data = NNNN - 4 bytes

    e.g. "0006ab" → length=6, payload=b"ab" (6-4=2 bytes)
    """
    packets = []
    i = 0
    while i < len(data):
        length = int(data[i:i+4], 16)
        if length == 0:
            packets.append(None)   # flush marker
            i += 4
        else:
            packets.append(data[i+4 : i+length])
            i += length
    return packets


def pkt_line(payload: str | bytes) -> bytes:
    """Encode a single pkt-line packet."""
    if isinstance(payload, str):
        payload = payload.encode()
    length = len(payload) + 4   # +4 for the length field itself
    return f"{length:04x}".encode() + payload


FLUSH = b"0000"


def discover_refs(url: str) -> tuple[dict[str, str], list[str]]:
    """
    Step 1 of Smart HTTP: GET /info/refs?service=git-upload-pack

    Returns:
        refs        — dict of { ref_name: sha }
        capabilities — list of server capability strings
    """
    ctx  = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode    = ssl.CERT_NONE
    resp = urllib.request.urlopen(
        f"{url}/info/refs?service=git-upload-pack",
        timeout=30,
        context=ctx,
    )
    data = resp.read()
    packets = pkt_line_read_all(data)

    # First packet must be "# service=git-upload-pack\n"
    # Then a flush, then the actual ref advertisements
    refs        = {}
    capabilities = []

    for pkt in packets:
        if pkt is None or pkt.startswith(b"# service="):
            continue

        line = pkt.rstrip(b"\n")

        # First ref line carries capabilities after \0
        if b"\x00" in line:
            ref_part, cap_part = line.split(b"\x00", 1)
            capabilities = cap_part.decode().split()
            line = ref_part

        sha, name = line.decode().split(" ", 1)
        refs[name] = sha

    return refs, capabilities


def fetch_pack(url: str, want_shas: list[str]) -> bytes:
    """
    Step 2 of Smart HTTP: POST git-upload-pack

    Send a list of "want <sha>" lines followed by "done".
    The server responds with a PACK file (possibly prefixed with sideband data).

    Side-band-64k multiplexes data over 3 channels:
        channel 1 (0x01) = pack data
        channel 2 (0x02) = progress messages (stderr)
        channel 3 (0x03) = error messages
    """
    body = b""
    for i, sha in enumerate(want_shas):
        if i == 0:
            # First want line carries capability requests
            body += pkt_line(f"want {sha} side-band-64k\n")
        else:
            body += pkt_line(f"want {sha}\n")
    body += FLUSH
    body += pkt_line("done\n")

    req = urllib.request.Request(
        f"{url}/git-upload-pack",
        data=body,
        headers={"Content-Type": "application/x-git-upload-pack-request"},
    )
    ctx  = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode    = ssl.CERT_NONE
    resp = urllib.request.urlopen(req, timeout=60, context=ctx)
    raw  = resp.read()

    # Demux sideband: reassemble channel-1 (pack data) packets
    pack_data = b""
    packets   = pkt_line_read_all(raw)
    for pkt in packets:
        if pkt is None:
            continue
        channel = pkt[0]
        payload = pkt[1:]
        if channel == 1:
            pack_data += payload
        elif channel == 2:
            print(payload.decode(errors="replace"), end="", file=sys.stderr)
        elif channel == 3:
            print("remote error:", payload.decode(errors="replace"), file=sys.stderr)

    return pack_data


# ─── Clone: PACK File Parser ───────────────────────────────────────────────────

def read_varint_pack(data: bytes, pos: int) -> tuple[int, int]:
    """
    Read the type+size encoded in the first byte(s) of a pack object entry.

    First byte layout:  [continue][type(3)][size(4)]
    Subsequent bytes:   [continue][size(7)]

    Returns (size, new_pos).
    The type is extracted separately by the caller from the first byte.
    """
    byte  = data[pos]; pos += 1
    size  = byte & 0x0F        # lower 4 bits of first byte
    shift = 4
    while byte & 0x80:         # MSB set → more bytes follow
        byte   = data[pos]; pos += 1
        size  |= (byte & 0x7F) << shift
        shift += 7
    return size, pos


def read_varint(data: bytes, pos: int) -> tuple[int, int]:
    """
    Generic variable-length integer (used inside delta data).

    Each byte: [continue(1)][value(7)]
    Concatenate 7-bit groups LSB-first.
    """
    result = 0
    shift  = 0
    while True:
        byte   = data[pos]; pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            break
        shift += 7
    return result, pos


def read_ofs_offset(data: bytes, pos: int) -> tuple[int, int]:
    """
    Read the variable-length offset used by OBJ_OFS_DELTA.

    Unlike a plain varint, each continuation byte adds an implicit +1 before
    shifting, making offsets slightly larger to avoid ambiguity.

        n = 1 byte:   value = byte0 & 0x7F
        n = 2 bytes:  value = ((byte0 & 0x7F) + 1) << 7 | (byte1 & 0x7F)
        etc.
    """
    byte   = data[pos]; pos += 1
    result = byte & 0x7F
    while byte & 0x80:
        byte    = data[pos]; pos += 1
        result  = ((result + 1) << 7) | (byte & 0x7F)
    return result, pos


def apply_delta(base: bytes, delta: bytes) -> bytes:
    """
    Reconstruct an object by applying a binary delta to a base object.

    Delta format (after zlib decompression):
        [base size  : varint]
        [result size: varint]
        [instructions...]

    Instructions:
        Copy  (MSB=1):  1CCCCCCC — copy bytes from base
            bits 0-3: which of 4 offset bytes follow (little-endian)
            bits 4-6: which of 3 size   bytes follow (little-endian)
            if size == 0: treat as 0x10000

        Insert (MSB=0): 0LLLLLLL — insert L literal bytes that follow
    """
    pos = 0
    _base_size,   pos = read_varint(delta, pos)
    _result_size, pos = read_varint(delta, pos)

    result = bytearray()

    while pos < len(delta):
        cmd = delta[pos]; pos += 1

        if cmd & 0x80:                   # ── COPY from base ──
            offset = 0
            size   = 0
            for i in range(4):           # offset: up to 4 bytes, little-endian
                if cmd & (1 << i):
                    offset |= delta[pos] << (8 * i); pos += 1
            for i in range(3):           # size: up to 3 bytes, little-endian
                if cmd & (0x10 << i):
                    size |= delta[pos] << (8 * i);   pos += 1
            if size == 0:
                size = 0x10000
            result.extend(base[offset : offset + size])

        elif cmd:                        # ── INSERT literal bytes ──
            length = cmd & 0x7F
            result.extend(delta[pos : pos + length])
            pos += length

    return bytes(result)


PACK_OBJ_TYPES = {1: "commit", 2: "tree", 3: "blob", 4: "tag"}


def parse_pack(pack_data: bytes) -> dict[str, tuple[str, bytes]]:
    """
    Parse a PACK file and return all objects as { sha: (type, content) }.

    PACK header (12 bytes):
        bytes 0-3:  b"PACK"  magic
        bytes 4-7:  version  (big-endian uint32, usually 2)
        bytes 8-11: count    (big-endian uint32, number of objects)

    Each object entry:
        [type+size varint]
        [for OFS_DELTA: negative offset varint]
        [for REF_DELTA: 20-byte binary base SHA]
        [zlib-compressed data]

    Delta objects (OFS/REF) reference a base object and must be resolved
    after all non-delta objects are parsed.
    """
    assert pack_data[:4] == b"PACK", "Not a PACK file"
    _version, count = struct.unpack(">II", pack_data[4:12])
    pos = 12

    # First pass: collect raw (possibly delta) objects, keyed by their offset
    raw_objects: dict[int, dict] = {}   # offset → {type, data, base_sha/base_offset}

    for _ in range(count):
        obj_start = pos
        byte      = pack_data[pos]; pos += 1
        obj_type  = (byte >> 4) & 0x07   # bits 4-6 of first byte
        size      = byte & 0x0F
        shift     = 4
        while byte & 0x80:
            byte   = pack_data[pos]; pos += 1
            size  |= (byte & 0x7F) << shift
            shift += 7

        entry: dict = {"type": obj_type, "offset": obj_start}

        if obj_type == 6:                # OBJ_OFS_DELTA
            neg_offset, pos = read_ofs_offset(pack_data, pos)
            entry["base_offset"] = obj_start - neg_offset

        elif obj_type == 7:              # OBJ_REF_DELTA
            entry["base_sha"] = pack_data[pos:pos+20].hex()
            pos += 20

        # zlib-decompress the object data
        decomp      = zlib.decompressobj()
        entry["data"] = decomp.decompress(pack_data[pos:])
        pos        += len(pack_data[pos:]) - len(decomp.unused_data)

        raw_objects[obj_start] = entry

    # Second pass: resolve all delta objects into their final content
    resolved: dict[str, tuple[str, bytes]] = {}   # sha → (type_str, content)

    def resolve(offset: int) -> tuple[str, bytes]:
        """Recursively resolve an object at a given pack offset."""
        entry    = raw_objects[offset]
        obj_type = entry["type"]

        if obj_type in PACK_OBJ_TYPES:
            # Non-delta: content is already decompressed data
            return PACK_OBJ_TYPES[obj_type], entry["data"]

        elif obj_type == 6:              # OFS_DELTA
            base_type, base_content = resolve(entry["base_offset"])
            content = apply_delta(base_content, entry["data"])
            return base_type, content

        elif obj_type == 7:              # REF_DELTA
            base_sha = entry["base_sha"]
            if base_sha in resolved:
                base_type, base_content = resolved[base_sha]
            else:
                # Base object might already be in .git/objects from a prior clone
                base_type, base_content = read_object(base_sha)
            content = apply_delta(base_content, entry["data"])
            return base_type, content

        raise ValueError(f"Unknown object type {obj_type}")

    for offset in raw_objects:
        obj_type_str, content = resolve(offset)
        sha = write_object(obj_type_str, content)
        resolved[sha] = (obj_type_str, content)

    return resolved


# ─── Clone: Checkout ──────────────────────────────────────────────────────────

def checkout_tree(tree_sha: str, dest: str):
    """
    Recursively write tree contents to the filesystem.

    Walks the tree object and for each entry:
        blob → write file contents to disk
        tree → mkdir + recurse
    """
    entries = read_tree(tree_sha)
    os.makedirs(dest, exist_ok=True)

    for entry in entries:
        path = os.path.join(dest, entry["name"])
        mode = entry["mode"]
        sha  = entry["sha"]

        if mode.endswith("644") or mode.endswith("755"):    # blob
            _obj_type, content = read_object(sha)
            with open(path, "wb") as f:
                f.write(content)
            if mode.endswith("755"):
                os.chmod(path, 0o755)

        elif mode == "40000" or mode == "040000":           # subtree
            checkout_tree(sha, path)


def cmd_clone(url: str, dest: str):
    """
    Clone a remote git repository via the Smart HTTP protocol.

    Steps:
      1. Discover refs  (GET /info/refs?service=git-upload-pack)
      2. Fetch pack     (POST /git-upload-pack with want lines)
      3. Parse pack     (decompress + resolve deltas, write to .git/objects)
      4. Init .git      (HEAD, refs/heads/main)
      5. Checkout HEAD  (walk root tree, write files to dest)
    """
    # 1. Discover what refs the server has
    refs, _capabilities = discover_refs(url)

    # Find HEAD SHA — try common default branch names
    head_sha  = refs.get("HEAD") or refs.get("refs/heads/main") or refs.get("refs/heads/master")
    head_ref  = "refs/heads/main" if "refs/heads/main" in refs else "refs/heads/master"

    # Collect all ref SHAs to fetch
    want_shas = list({sha for sha in refs.values() if sha})

    # 2. Fetch the PACK containing all objects
    pack_data = fetch_pack(url, want_shas)

    # 3. Set up the .git directory inside dest
    os.makedirs(dest, exist_ok=True)
    git_dir = os.path.join(dest, ".git")
    os.makedirs(os.path.join(git_dir, "objects"), exist_ok=True)
    os.makedirs(os.path.join(git_dir, "refs", "heads"), exist_ok=True)

    # Temporarily chdir so write_object / read_object use the right .git
    original_dir = os.getcwd()
    os.chdir(dest)

    try:
        # 4. Parse the pack file — writes all objects to .git/objects
        parse_pack(pack_data)

        # 5. Write HEAD and branch ref
        with open(".git/HEAD", "w") as f:
            f.write(f"ref: {head_ref}\n")
        with open(f".git/{head_ref}", "w") as f:
            f.write(f"{head_sha}\n")

        # 6. Find the root tree from the HEAD commit and checkout
        _commit_type, commit_content = read_object(head_sha)
        # Commit content starts with "tree <sha>\n..."
        tree_sha = commit_content.split(b"\n")[0].split(b" ")[1].decode()
        checkout_tree(tree_sha, ".")

    finally:
        os.chdir(original_dir)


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
    elif command == "write-tree":
        cmd_write_tree()
    elif command == "commit-tree":
        # Usage: commit-tree <tree_sha> [-p <parent_sha>] -m <message>
        tree_sha   = sys.argv[2]
        args       = sys.argv[3:]
        parent_sha = None
        message    = None
        i = 0
        while i < len(args):
            if args[i] == "-p":
                parent_sha = args[i + 1]
                i += 2
            elif args[i] == "-m":
                message = args[i + 1]
                i += 2
            else:
                i += 1
        cmd_commit_tree(tree_sha, parent_sha, message)
    elif command == "clone":
        url  = sys.argv[2]
        dest = sys.argv[3]
        cmd_clone(url, dest)
    elif command == "hash-object":
        flag     = sys.argv[2]
        filepath = sys.argv[3]
        cmd_hash_object(flag, filepath)
    else:
        raise RuntimeError(f"Unknown command #{command}")


if __name__ == "__main__":
    main()
