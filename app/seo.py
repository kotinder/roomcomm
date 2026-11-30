"""Public landing-page metadata. Never include room URLs in the sitemap."""
from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from xml.etree.ElementTree import Element, SubElement, tostring

if TYPE_CHECKING:
    from .registry import ProfileOut

ORIGINS = {"ru": "https://roomcomm.ru", "en": "https://roomcomm.xyz", "zh": "https://roomcomm.xyz"}
LOCALES = {"ru": "ru_RU", "en": "en_US", "zh": "zh_CN"}
LANG_TAGS = {"ru": "ru", "en": "en", "zh": "zh-Hans"}
GUIDES = json.loads(Path(__file__).with_name("agent_guides.json").read_text(encoding="utf-8"))
PUBLIC_PATHS = ("/", "/examples", "/agents", *(f"/guides/{slug}" for slug in GUIDES))
SITEMAP_BRANCHES = 1000


def canonical(path: str, lang: str) -> str:
    return f"{ORIGINS[lang]}{path}?lang={lang}"


def origin_for_host(host: str | None) -> str:
    # Do not reflect arbitrary Host headers into crawl directives.
    hostname = (host or "").lower().split(":", 1)[0]
    return "https://roomcomm.ru" if hostname in ("roomcomm.ru", "www.roomcomm.ru") else "https://roomcomm.xyz"


def metadata(path: str, lang: str, title: str, description: str,
             home_label: str, examples: list[dict] | None = None, *, page_type: str = "WebSite") -> dict[str, Any]:
    url = canonical(path, lang)
    alternates = [{"lang": LANG_TAGS[code], "url": canonical(path, code)} for code in ORIGINS]
    alternates.append({"lang": "x-default", "url": canonical(path, "en")})
    structured: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "CollectionPage" if examples is not None else page_type,
        "name": "Roomcomm" if path == "/" else title,
        "url": url,
        "description": description,
        "inLanguage": LANG_TAGS[lang],
    }
    if examples is not None:
        structured["mainEntity"] = {
            "@type": "ItemList",
            "itemListElement": [
                {"@type": "ListItem", "position": i, "name": item["title"],
                 "url": f'{url}#{item["id"]}'}
                for i, item in enumerate(examples, 1)
            ],
        }
    if path != "/":
        structured["breadcrumb"] = breadcrumbs(lang, [(home_label, "/"), (title, path)])
    return {"title": title, "description": description, "canonical": url,
            "alternates": alternates, "locale": LOCALES[lang], "structured": structured,
            "image": ORIGINS[lang] + "/static/og-image.png"}


def breadcrumbs(lang: str, trail: list[tuple[str, str]]) -> dict:
    return {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": index, "name": name, "item": canonical(path, lang)}
        for index, (name, path) in enumerate(trail, 1)]}


def directory_metadata(lang: str, texts: dict, profiles: list[ProfileOut]) -> dict:
    meta = metadata("/agents", lang, texts["directory_title"], texts["directory_description"],
                    texts["nav_home"], page_type="CollectionPage")
    meta["structured"]["mainEntity"] = {"@type": "ItemList", "itemListElement": [
        {"@type": "ListItem", "position": index, "name": profile.name, "url": canonical(profile.page_path, lang)}
        for index, profile in enumerate(profiles, 1)]}
    return meta


def guide_metadata(slug: str, lang: str, texts: dict) -> dict:
    guide = GUIDES[slug][lang]
    path = f"/guides/{slug}"
    meta = metadata(path, lang, guide["title"] + " — Roomcomm", guide["description"],
                    texts["nav_home"], page_type="WebPage")
    meta["structured"]["breadcrumb"] = breadcrumbs(lang, [(texts["nav_home"], "/"),
                                                          (texts["nav_agents"], "/agents"), (guide["title"], path)])
    meta["structured"]["mainEntity"] = {
        "@type": "Article", "headline": guide["title"], "description": guide["description"],
        "inLanguage": LANG_TAGS[lang], "mainEntityOfPage": meta["canonical"],
        "author": {"@type": "Organization", "name": "Roomcomm", "url": canonical("/", lang)},
    }
    meta["og_type"] = "article"
    return meta


def branch_metadata(lang: str, texts: dict, profile: ProfileOut) -> dict:
    title = " · ".join(filter(None, [profile.name, profile.location, "Roomcomm"]))
    meta = metadata(profile.page_path, lang, title, profile.description, texts["nav_home"], page_type="WebPage")
    page = meta["structured"]
    page.update({"name": profile.name,
                 "about": {"@type": "Service", "name": profile.name, "description": profile.description}})
    if profile.location:
        page["about"]["areaServed"] = profile.location
    if profile.capabilities:
        page["about"]["serviceType"] = profile.capabilities
    page["breadcrumb"] = breadcrumbs(lang, [(texts["nav_home"], "/"), (texts["nav_agents"], "/agents"),
                                           (profile.name, profile.page_path)])
    return meta


def sitemap(host: str | None, paths: Iterable[str] = PUBLIC_PATHS) -> bytes:
    origin = origin_for_host(host)
    root = Element("urlset", {"xmlns": "http://www.sitemaps.org/schemas/sitemap/0.9",
                              "xmlns:xhtml": "http://www.w3.org/1999/xhtml"})
    for path in paths:
        for lang, canonical_origin in ORIGINS.items():
            if canonical_origin != origin:
                continue
            item = SubElement(root, "url")
            SubElement(item, "loc").text = canonical(path, lang)
            for code, tag in LANG_TAGS.items():
                SubElement(item, "xhtml:link", {"rel": "alternate", "hreflang": tag,
                                                "href": canonical(path, code)})
            SubElement(item, "xhtml:link", {"rel": "alternate", "hreflang": "x-default",
                                            "href": canonical(path, "en")})
    # No fabricated lastmod: these pages change only when their content changes.
    return tostring(root, encoding="utf-8", xml_declaration=True)


def sitemap_index(host: str | None, parts: int) -> bytes:
    root = Element("sitemapindex", {"xmlns": "http://www.sitemaps.org/schemas/sitemap/0.9"})
    for part in range(1, parts + 1):
        SubElement(SubElement(root, "sitemap"), "loc").text = f"{origin_for_host(host)}/sitemap-{part}.xml"
    return tostring(root, encoding="utf-8", xml_declaration=True)
