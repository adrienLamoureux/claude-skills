"""tally: print the number of words, or of lines with --lines, in a file."""
import sys


def main(argv):
    lines = "--lines" in argv
    paths = [a for a in argv if a != "--lines"]
    with open(paths[0], encoding="utf-8") as fh:
        text = fh.read()
    print(len(text.splitlines()) if lines else len(text.split()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
