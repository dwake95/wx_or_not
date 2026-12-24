#!/usr/bin/env python3
"""Fold a page and its data into one HTML file that opens anywhere.

    render.py dashboards/storm/index.html OUT.html data=storm.json
    render.py dashboards/results/index.html OUT.html sites=site.json system=system.json

A file opened from disk cannot fetch its neighbours, so each JSON goes into the
matching <script type="application/json" id="..."> tag. Written beside the
target and renamed, so a reader never sees half a file.
"""
import json
import os
import sys
from pathlib import Path


def render(page: Path, out: Path, data: dict) -> None:
    html = page.read_text(encoding='utf-8')
    for tag, obj in data.items():
        slot = f'<script type="application/json" id="{tag}"></script>'
        if slot not in html:
            raise SystemExit(f'{page} has no data slot "{tag}"')
        body = json.dumps(obj, separators=(',', ':')).replace('<', '\\u003c')
        html = html.replace(slot, slot.replace('></script>', f'>{body}</script>'))
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix('.tmp')
    tmp.write_text(html, encoding='utf-8')
    os.replace(tmp, out)


if __name__ == '__main__':
    if len(sys.argv) < 4:
        raise SystemExit(__doc__)
    render(Path(sys.argv[1]), Path(sys.argv[2]),
           {k: json.loads(Path(v).read_text()) for k, v in (a.split('=', 1) for a in sys.argv[3:])})
