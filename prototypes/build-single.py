# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

# Makes one self-contained file per prototype in single/, with the stylesheet,
# the script and the fonts inside it, so that a page opens by double-click or
# in a preview that does not load local script files. Run: python3 -I build-single.py
import base64, pathlib, re
here = pathlib.Path(__file__).parent
out = here / "single"; out.mkdir(exist_ok=True)
css = (here / "proto.css").read_text()
def font(m):
    data = base64.b64encode((here / m.group(1)).read_bytes()).decode()
    return f'url("data:font/woff2;base64,{data}")'
css = re.sub(r'url\("(fonts/[^"]+)"\)', font, css)
js = (here / "proto.js").read_text()
for page in ["index", "ha-first-run", "standalone-first-run", "chapters", "repair"]:
    html = (here / f"{page}.html").read_text()
    html = html.replace('<link rel="stylesheet" href="proto.css">', f"<style>\n{css}\n</style>")
    html = html.replace('<script src="proto.js"></script>', f"<script>\n{js}\n</script>")
    (out / f"{page}.html").write_text(html)
    print(page, len(html) // 1024, "KB")
