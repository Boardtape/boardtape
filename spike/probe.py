# Inside the container: resident memory and bytes read from disk by every process but this one.
import os, sys
rss = anon = disk = 0
for p in filter(str.isdigit, os.listdir("/proc")):
    if int(p) == os.getpid(): continue
    try:
        st = dict(l.split(":", 1) for l in open(f"/proc/{p}/status"))
        if "VmRSS" not in st or "probe" in open(f"/proc/{p}/cmdline").read(): continue
        rss += int(st["VmRSS"].split()[0]); anon += int(st["RssAnon"].split()[0])
        disk += int(dict(l.split(":") for l in open(f"/proc/{p}/io"))["read_bytes"])
    except (OSError, KeyError): pass
if "evict" in sys.argv:
    for d, _, fs in os.walk("/data/work/media"):
        for f in fs:
            fd = os.open(os.path.join(d, f), os.O_RDONLY); os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED); os.close(fd)
print(f"{rss/1024:.0f} {anon/1024:.0f} {disk/1e6:.1f}")
