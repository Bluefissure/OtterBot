import json
import re
from functools import cache
from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Response

router = APIRouter()
_SOURCE = Path(__file__).resolve().parents[1] / 'db' / 'PlotQuest.json'
_WIKI = re.compile(r'href="https://ff14\.huijiwiki\.com/wiki/([^"#]+)"')


@cache
def _catalog() -> bytes:
    quests = []
    for row in json.loads(_SOURCE.read_bytes()):
        fields = row['fields']
        match = _WIKI.search(fields['tooltip_html'])
        title = unquote(match[1]) if match else ''
        quest = dict(id=row['pk'], name=fields['name'], pre=fields['pre_quests'],
                     main=fields['quest_type'] == 3)
        if fields['is_deprecated']:
            quest['retired'] = True
        if title.startswith('任务:') and '{' not in title and title[3:] != fields['name']:
            quest['wiki'] = title[3:]
        quests.append(quest)
    return json.dumps(quests, ensure_ascii=False, separators=(',', ':')).encode()


@router.get('/quest')
def catalog() -> Response:
    try:
        data = _catalog()
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, '任务资料暂不可用') from None
    return Response(data, media_type='application/json', headers={'Cache-Control': 'public, max-age=3600'})
