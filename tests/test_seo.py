"""Check the HTML and sitemap a crawler receives, including mirror URLs."""
import json
import re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlsplit
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.database import get_session
from app.main import app

GUIDE_PATHS = ("/guides/personal-ai-assistant", "/guides/ai-booking", "/guides/publish-business-agent",
               "/guides/agent-economy")


@pytest.fixture(autouse=True)
def directory_db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)

    def sessions():
        with Session(engine) as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, sessions)
    yield
    engine.dispose()


class Head(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.meta = {}
        self.json_text = ""
        self.in_json = False
        self.feed(html.split("</head>")[0])

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link":
            self.links.append(attrs)
        if tag == "meta":
            self.meta[attrs.get("name") or attrs.get("property")] = attrs.get("content")
        if tag == "script":
            self.in_json = attrs.get("type") == "application/ld+json"

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_json = False

    def handle_data(self, data):
        if self.in_json:
            self.json_text += data

    @property
    def canonical(self):
        values = [link["href"] for link in self.links if link.get("rel") == "canonical"]
        assert len(values) == 1
        return values[0]


@pytest.mark.parametrize("path", ["/", "/examples", "/agents"])
@pytest.mark.parametrize("host", ["roomcomm.xyz", "roomcomm.ru"])
@pytest.mark.parametrize("lang,target", [("ru", "roomcomm.ru"), ("en", "roomcomm.xyz"), ("zh", "roomcomm.xyz")])
def test_localized_marketing_metadata(path, host, lang, target):
    client = TestClient(app, base_url=f"https://{host}")
    # Explicit language must win over both the cookie and the domain default.
    client.cookies.set("lang", "en" if lang != "en" else "ru")
    response = client.get(f"{path}?lang={lang}&utm_source=test")
    assert response.status_code == 200
    head = Head(response.text)
    assert head.canonical == f"https://{target}{path}?lang={lang}"
    assert head.meta["og:url"] == head.canonical
    assert head.meta["description"] == head.meta["og:description"]
    assert len(head.meta["description"]) > 40
    assert head.meta["twitter:card"] == "summary_large_image"
    assert head.meta["og:image"] == f"https://{target}/static/og-image.png"
    alternates = {link["hreflang"]: link["href"] for link in head.links if "hreflang" in link}
    assert set(alternates) == {"ru", "en", "zh-Hans", "x-default"}
    assert alternates["ru"] == f"https://roomcomm.ru{path}?lang=ru"
    assert alternates["x-default"] == alternates["en"]
    structured = json.loads(head.json_text)
    assert structured["url"] == head.canonical
    assert structured["inLanguage"] == ("zh-Hans" if lang == "zh" else lang)
    if path == "/examples":
        items = structured["mainEntity"]["itemListElement"]
        assert len(items) == 7
        for item in items:
            anchor = urlsplit(item["url"]).fragment
            assert f'id="{anchor}"' in response.text
            assert item["name"] in response.text
        assert structured["breadcrumb"]["itemListElement"][0]["item"] == f"https://{target}/?lang={lang}"
    elif path == "/agents":
        assert structured["@type"] == "CollectionPage"
        assert structured["mainEntity"]["itemListElement"] == []
    else:
        expected = {"ru": "Объедините AI-агентов", "en": "Connect AI agents", "zh": "让 AI 智能体"}
        assert expected[lang] in head.meta["description"]


@pytest.mark.parametrize("host,count", [("roomcomm.ru", 7), ("roomcomm.xyz", 14)])
def test_sitemap_contains_only_own_canonical_pages_with_reciprocal_languages(host, count):
    client = TestClient(app, base_url=f"https://{host}")
    response = client.get("/sitemap.xml")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9", "x": "http://www.w3.org/1999/xhtml"}
    entries = ElementTree.fromstring(response.content).findall("s:url", ns)
    assert len(entries) == count
    for entry in entries:
        url = entry.findtext("s:loc", namespaces=ns)
        assert urlsplit(url).netloc == host
        assert urlsplit(url).path in ("/", "/examples", "/agents", *GUIDE_PATHS)
        head = Head(client.get(url).text)
        assert head.canonical == url
        alternates = {node.attrib["hreflang"]: node.attrib["href"] for node in entry.findall("x:link", ns)}
        assert alternates == {link["hreflang"]: link["href"] for link in head.links if "hreflang" in link}
        # Every alternate points back to the same complete language set.
        for alternate in alternates.values():
            target_head = Head(client.get(alternate).text)
            assert {link["hreflang"]: link["href"] for link in target_head.links if "hreflang" in link} == alternates
    robots = client.get("/robots.txt").text
    assert f"Sitemap: https://{host}/sitemap.xml" in robots
    assert "Disallow: /api/" in robots and "Disallow: /admin" in robots


def test_untrusted_host_cannot_poison_canonical_or_sitemap():
    client = TestClient(app, base_url="https://untrusted.example")
    assert "untrusted.example" not in Head(client.get("/examples?lang=ru").text).canonical
    for path in ("/robots.txt", "/sitemap.xml"):
        assert "untrusted.example" not in client.get(path).text


@pytest.mark.parametrize("lang", ["ru", "en", "zh"])
def test_guides_are_discoverable_localized_and_lead_to_the_workflow(lang):
    def related_paths(html):
        nav = html.split('<nav class="directory-reading"', 1)[1].split('</nav>', 1)[0]
        return set(re.findall(r'href="([^"]+)"', nav))

    client = TestClient(app)
    for source in ("/", "/agents"):
        html = client.get(source, params={"lang": lang}).text
        assert related_paths(html) == {f"{p}?lang={lang}" for p in GUIDE_PATHS}
    titles, descriptions = set(), set()
    for path in GUIDE_PATHS:
        response = client.get(path, params={"lang": lang})
        assert response.status_code == 200
        article = response.text.split('<article class="directory-guide">', 1)[1].split('</article>', 1)[0]
        head = Head(response.text)
        data = json.loads(head.json_text)["mainEntity"]
        assert [unescape(h) for h in re.findall(r'<h1>(.*?)</h1>', article)] == [data["headline"]]
        assert data["@type"] == "Article" and data["mainEntityOfPage"] == head.canonical
        assert head.meta["og:type"] == "article"
        assert article.count("<section><h2>") == 3
        if path.endswith("/agent-economy"):
            assert 'data-dialogue' in article and article.count('<li><strong>') == 7
            assert 'TO-27' in article or 'ТО‑27' in article
        destination, = re.findall(r'<a class="secondary-action" href="([^"]+)"', article)
        assert destination == ("/agents/manage" if path.endswith("business-agent") else "/agents") + f"?lang={lang}"
        assert client.get(destination).status_code == 200
        assert related_paths(response.text) == {f"{p}?lang={lang}" for p in GUIDE_PATHS if p != path}
        titles.add(data["headline"])
        descriptions.add(head.meta["description"])
    assert len(titles) == len(descriptions) == len(GUIDE_PATHS)
    assert client.get("/guides/missing").status_code == 404
