"""Zip the extension directory into an .xpi: pack.py OUT FILE..."""

import sys
import zipfile
from pathlib import Path


def main(out: str, *files: str) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(files):
            # Fixed timestamps keep the archive byte-identical across builds.
            info = zipfile.ZipInfo(Path(f).name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, Path(f).read_bytes())


if __name__ == "__main__":
    main(*sys.argv[1:])
