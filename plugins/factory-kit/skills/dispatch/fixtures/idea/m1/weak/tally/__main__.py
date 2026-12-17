"""tally: print the number of words in a file."""
import sys


def main(argv):
    with open(argv[0], encoding="utf-8") as fh:
        print(len(fh.read().split(" ")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
