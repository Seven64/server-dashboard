"""Belegungs-Scan: liest nur Verzeichniseinträge und Größen, öffnet keine Dateien.

Aufruf: python3 -m serverdash.scan ZIELDATEI WURZEL [WURZEL ...]
Knotenformat: [Name, Bytes, Kategorie, Dateien, Kinder|None]; Dateien haben Kinder = None.
"""
import json
import os
import stat
import sys
import time

MEDIA, IMAGES, SYSTEM, ARCHIVE, DATABASE, LOGS, CODE, OTHER = range(8)
CATEGORIES = [
    "Medien und Dokumente", "Container-Images", "System und Programme", "Archive und Backups",
    "Datenbanken", "Logs", "Code und Web", "Sonstiges",
]
_EXT = {
    MEDIA: "mp4 mkv avi mov webm m4v mp3 flac wav ogg m4a aac jpg jpeg png gif webp heic heif bmp tif tiff svg "
           "dng cr2 nef raw pdf doc docx xls xlsx ppt pptx odt ods epub srt ass nfo psd",
    ARCHIVE: "zip tar gz tgz bz2 xz zst 7z rar iso img bak backup dump qcow2 vmdk deb rpm",
    DATABASE: "db sqlite sqlite3 ibd frm myd myi mdb ldb sst wal rdb aof bson sql",
    LOGS: "log journal out",
    CODE: "js mjs cjs ts tsx jsx css html htm php py pyc rb go rs c h cpp java class json yml yaml toml xml map md vue sh",
    SYSTEM: "so ko bin exe dll mo a o snap cache",
}
EXT = {e: cat for cat, names in _EXT.items() for e in names.split()}

IMAGE_MARKS = ("/overlay2/", "/io.containerd.", "/image/overlay", "/rootfs/overlayfs", "/buildkit/")
SYSTEM_PREFIXES = ("/usr/", "/lib/", "/boot/", "/snap/", "/var/lib/snapd/", "/bin/", "/sbin/", "/etc/", "/var/lib/apt/",
                   "/var/lib/dpkg/", "/var/cache/apt/")
MAX_CHILDREN = 80


def categorize(path, name):
    if any(m in path for m in IMAGE_MARKS):
        return IMAGES
    if name == "swapfile" or path.startswith(SYSTEM_PREFIXES):
        return SYSTEM
    if path.startswith("/var/log/") or ".log." in name:
        return LOGS
    if name.startswith(("ibdata", "ib_logfile", "undo0", "ibtmp")):
        return DATABASE
    return EXT.get(name.rpartition(".")[2].lower(), OTHER) if "." in name else OTHER


def size_of(st):
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


def scan(root):
    """Baum eines Dateisystems. Andere Dateisysteme darunter und Hardlink-Doppel zählen nicht mit."""
    root = os.path.abspath(root)
    info = os.lstat(root)
    used = 0
    if hasattr(os, "statvfs"):
        vfs = os.statvfs(root)
        used = (vfs.f_blocks - vfs.f_bfree) * vfs.f_frsize
    keep = max(1 << 20, used // 50000)
    seen, errors = set(), [0]

    def walk(path, name, own):
        cats = [0] * len(CATEGORIES)
        cats[OTHER] = own
        rest_cats = [0] * len(CATEGORIES)
        files = rest_files = 0
        kept = []

        def fold(node, sub):
            nonlocal rest_files
            rest_files += node[3]
            for i, v in enumerate(sub):
                rest_cats[i] += v

        try:
            with os.scandir(path) as it:
                entries = list(it)
        except OSError:
            errors[0] += 1
            entries = []
        for entry in entries:
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                errors[0] += 1
                continue
            if st.st_dev and st.st_dev != info.st_dev:
                continue
            if stat.S_ISDIR(st.st_mode):
                node, sub = walk(entry.path, entry.name, size_of(st))
            else:
                if st.st_nlink > 1:
                    if st.st_ino in seen:
                        continue
                    seen.add(st.st_ino)
                size, cat = size_of(st), categorize(entry.path.replace(os.sep, "/"), entry.name)
                node, sub = [entry.name, size, cat, 1, None], [0] * len(CATEGORIES)
                sub[cat] = size
            files += node[3]
            for i, v in enumerate(sub):
                cats[i] += v
            if node[1] >= keep:
                kept.append((node, sub))
            else:
                fold(node, sub)
        kept.sort(key=lambda pair: -pair[0][1])
        for node, sub in kept[MAX_CHILDREN:]:
            fold(node, sub)
        children = [node for node, _ in kept[:MAX_CHILDREN]]
        if children and sum(rest_cats):
            children.append(["", sum(rest_cats), rest_cats.index(max(rest_cats)), rest_files, None])
        return [name, sum(cats), cats.index(max(cats)), files, children], cats

    tree, cats = walk(root, root, size_of(info))
    return {"root": root, "used": used, "tree": tree, "cats": cats, "errors": errors[0]}


def main(target, roots):
    sys.setrecursionlimit(20000)
    result = {"started": time.time(), "roots": [scan(r) for r in roots]}
    result["finished"] = time.time()
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(result, f, separators=(",", ":"))  # ASCII-JSON: auch nicht dekodierbare Dateinamen bleiben gültig
    os.replace(tmp, target)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
