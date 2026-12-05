import argparse
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["backup", "restore"])
    parser.add_argument("file")
    parser.add_argument("--db")
    parser.add_argument("--into")
    parser.parse_args()
    return 0


if __name__ == "__main__":
    sys.exit(main())
