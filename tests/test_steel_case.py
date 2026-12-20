"""Both public pages should show the same simulation and link to its three logs."""
import re
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from app import i18n
from app.main import app


LOGS = {
    "case_room_deal": "/93f7eae6-844a-433a-b01f-520da2816376",
    "case_room_ship": "/ac095245-372b-4ea6-b1e0-97461baa8524",
    "case_room_credit": "/f691a8eb-91fa-425f-b0db-844abbd6f80b",
}
OLD_LOGS = (
    "4a90fcc6-ea89-4526-97bf-2cadb9c26edb",
    "12a82898-fac3-4558-a472-d0cb801332be",
    "272266fa-eaa3-4acd-97c2-4fae6302ec27",
)


class Case(HTMLParser):
    """Read the section containing the logs, independent of CSS and layout."""

    def __init__(self, html):
        super().__init__()
        self.links = {}
        self.text = ""
        self.parts = None
        self.href = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "section":
            self.parts = []
            self.anchors = {}
        if tag == "a":
            self.href = dict(attrs).get("href")

    def handle_data(self, data):
        if self.parts is not None:
            self.parts.append(data)
            if self.href:
                self.anchors[self.href] = self.anchors.get(self.href, "") + data

    def handle_endtag(self, tag):
        if tag == "a":
            self.href = None
        if tag == "section":
            if LOGS["case_room_deal"] in self.anchors:
                self.text = " ".join(" ".join(self.parts).split())
                self.links = self.anchors
            self.parts = None


@pytest.mark.parametrize("path", ["/", "/examples"])
@pytest.mark.parametrize(("lang", "product", "roles", "tasks", "confirmations"), [
    ("ru", "арматур", r"(?:пять|5)\s+рол", "задач", "подтвержден"),
    ("en", "rebar", r"(?:five|5)\s+roles", "tasks", "confirmations|approvals|handshakes"),
    ("zh", "钢筋", r"(?:五|5)\s*个?\s*角色", "任务", "确认|握手"),
], ids=["ru", "en", "zh"])
def test_steel_simulation(path, lang, product, roles, tasks, confirmations):
    response = TestClient(app).get(f"{path}?lang={lang}")
    assert response.status_code == 200
    for old in OLD_LOGS:
        assert old not in response.text
    case = Case(response.text)
    for label, url in LOGS.items():
        assert url in case.links and i18n.t(lang)[label] in case.links[url]
    assert product in case.text.lower()
    assert any("Codex" in sentence and re.search(roles, sentence, re.I)
               for sentence in re.split(r"[.!?。]", case.text))
    assert not re.search(r"DeepSeek Harness|Giga Cowork|32\s*(мин|min|分钟)|52\s*(сообщ|messages|条)", case.text)
    if path == "/":
        assert re.search(rf"(?<!\d)6(?!\d)\D{{0,25}}(?:{tasks})", case.text, re.I)
        assert re.search(rf"(?<!\d)10(?!\d)\D{{0,25}}(?:{confirmations})", case.text, re.I)
        assert re.search(r"(?<!\d)8[ ,]?405[ ,]?300(?!\d)", case.text)
