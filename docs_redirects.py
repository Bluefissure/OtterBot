"""Keep archived guides reachable by URL without mixing them into v2 search."""
from pathlib import Path
from urllib.parse import quote


def on_page_markdown(markdown, *, page, **kwargs):
    path = page.file.src_uri
    if path.startswith('legacy/') and path != 'legacy/index.md':
        page.meta['search'] = {'exclude': True}


def on_post_build(config):
    site = Path(config.site_dir)
    docs = Path(config.docs_dir)
    for page in (docs / 'legacy').glob('*.md'):
        if (docs / page.name).exists():
            continue
        target = f'../legacy/{quote(page.stem)}/'
        old = site / page.stem
        old.mkdir(exist_ok=True)
        (old / 'index.html').write_text(
            '<!doctype html><html lang="zh"><meta charset="utf-8">'
            '<meta name="robots" content="noindex"><title>v1 历史文档</title>'
            f'<script>location.replace("{target}" + location.hash)</script>'
            f'<a href="{target}">前往 v1 历史文档</a></html>', encoding='utf-8',
        )
