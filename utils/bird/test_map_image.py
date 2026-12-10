import json
import os
import tempfile
import unittest
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from utils.bird.map_image import HuntMapRenderer, _pixel
from utils.bird.protocol import parse_message


def png(color, size):
    output = BytesIO()
    Image.new("RGBA", size, color).save(output, "PNG")
    return output.getvalue()


class HuntMapTests(unittest.TestCase):
    def test_catalog_assets_are_reused_and_each_report_gets_its_own_flag(self):
        name = "\u4e2d\u62c9\u8bfa\u897f\u4e9a"
        assets = {
            "territory.json": json.dumps({"data": [{
                "id": 134, "name": {"chs": name},
                "map": {"image": "s1f100", "sizeFactor": 200, "offsetX": 7},
            }]}).encode(),
            "mapmarker.json": json.dumps({"data": [{
                "mapImage": "s1f100",
                "markers": [
                    {"x": 8, "y": 8, "icon": 60453, "dataType": 3, "name": {"chs": name}},
                    {"x": 15, "y": 5, "icon": 0, "name": {"chs": name}},
                ],
            }]}).encode(),
            "maps/1024/s1f100.png": png("black", (128, 128)),
            "mapicons/ori/60453.png": png("lime", (16, 16)),
            "mapicons/ori/60561.png": png("red", (32, 32)),
        }
        event = parse_message("h/101/1042/2962",
                              b'{"m":134,"hp":100,"c":{"x":1125,"y":1125}}')
        with tempfile.TemporaryDirectory() as directory:
            renderer = HuntMapRenderer("https://example.invalid/catalog", directory)
            with patch.object(renderer, "_download", side_effect=assets.__getitem__) as download:
                data, territory = renderer.render(event)
                self.assertEqual(territory, name)
                self.assertCountEqual([call.args[0] for call in download.call_args_list], assets)

            with Image.open(BytesIO(data)) as image:
                red, green, blue = image.getpixel((512, 512))
                self.assertGreater(red, green + blue)
                mx, my = _pixel(8, 8, 200)
                self.assertGreater(image.getpixel((mx, my))[1], 220)
                self.assertGreater(image.crop((mx - 45, my + 15, mx + 45, my + 40))
                                   .getextrema()[0][1], 180)
                lx, ly = _pixel(15, 5, 200)
                self.assertEqual(image.crop((lx - 45, ly - 12, lx + 45, ly + 12))
                                 .getextrema()[0][1], 0)

            restarted = HuntMapRenderer("https://example.invalid/catalog", directory)
            with patch.object(restarted, "_download", side_effect=OSError) as download:
                moved, _ = restarted.render(replace(event, x=1325))
                self.assertNotEqual(moved, data)
                download.assert_not_called()

            os.utime(Path(directory) / "territory.json", (0, 0))
            offline = HuntMapRenderer("https://example.invalid/catalog", directory)
            with patch.object(offline, "_download", side_effect=OSError) as download:
                with self.assertLogs("utils.bird.map_image", "WARNING"):
                    self.assertEqual(offline.render(event), (data, name))
                self.assertEqual(offline.render(event), (data, name))
                download.assert_called_once_with("territory.json")
