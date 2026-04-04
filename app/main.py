import sys
import os
import zlib


def main():
    # You can use print statements as follows for debugging, they'll be visible when running tests.
    print("Logs from your program will appear here!", file=sys.stderr)

    command = sys.argv[1]
    if command == "init":
        os.mkdir(".git")
        os.mkdir(".git/objects")
        os.mkdir(".git/refs")
        with open(".git/HEAD", "w") as f:
            f.write("ref: refs/heads/main\n")
        print("Initialized git directory")
    elif command == "cat-file":
        flag = sys.argv[2]
        sha = sys.argv[3]
        path = f".git/objects/{sha[:2]}/{sha[2:]}"
        with open(path, "rb") as f:
            raw = zlib.decompress(f.read())
        # format: "<type> <size>\0<content>"
        null_idx = raw.index(b"\x00")
        content = raw[null_idx + 1:]
        if flag == "-p":
            sys.stdout.buffer.write(content)
    else:
        raise RuntimeError(f"Unknown command #{command}")


if __name__ == "__main__":
    main()
