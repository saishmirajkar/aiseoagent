"""HTML -> Site Model fields (selectolax/lexbor for speed, extruct for microdata/RDFa)."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from selectolax.lexbor import LexborHTMLParser, LexborNode

from app.crawler.simhash import content_hash, simhash, tokens
from app.crawler.urls import SiteScope, filename_of, normalize_url
from app.sitemodel.types import ImageRec, LinkRec, PageData

SR_ONLY = re.compile(r"\b(screen-reader-text|sr-only|visually-hidden|screen-reader-only|assistive-text)\b", re.I)

log = logging.getLogger(__name__)

STRIP_FOR_TEXT = ["script", "style", "noscript", "template", "svg", "iframe", "object", "canvas"]
# site chrome that is not the page's own content (menus, drawers, pop-ups, hidden copies)
CHROME = ('nav, [role="navigation"], dialog, [role="dialog"], [aria-hidden="true"], [hidden], '
          # form honeypots (Gravity Forms) carry a random label on every load, which would change the page text
          '.gform_validation_container')
PAGE_FRAME = ('header, footer, aside, [role="banner"], [role="contentinfo"], [role="complementary"], '
              # Shopify section groups (header, announcement bar, footer) wrap the site chrome; the page's own
              # sections use "template--" ids. Older themes use fixed ids.
              '[id^="shopify-section-sections--"], #shopify-section-header, #shopify-section-footer, '
              '#shopify-section-announcement-bar')
MOUNT_IDS = ("root", "app", "__next", "__nuxt", "___gatsby", "svelte", "main-app")
_WS = re.compile(r"\s+")
_PHONE = re.compile(r"(?<![\w/])(\+?\(?\d[\d\s().\-]{7,18}\d)(?![\w/])")


# street number + 1-3 name words starting with a letter or an ordinal ("2021 3020 S Broadway": 2021 isn't a street)
STREET = re.compile(r"(?<!\d)\b(\d{2,6})\s+((?:[nsew]\.?\s+|north\s+|south\s+|east\s+|west\s+)?"
                    r"(?:[a-z][a-z0-9.]*|\d+(?:st|nd|rd|th))(?:\s+(?:[a-z][a-z0-9.]*|\d+(?:st|nd|rd|th))){0,2}?)\s+"
                    r"(st|street|ave|avenue|blvd|boulevard|rd|road|dr|drive|way|ln|lane|ct|court|pl|place|pkwy|hwy|"
                    r"broadway)\b\.?", re.I)


_TRAILING_US_PHONE = re.compile(r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}$")


def _trim_phone(cand: str) -> str:
    """A ZIP code or house number run into the phone ("CA 90013 (626) 864-0090") makes one long digit run;
    keep the phone at its end."""
    if cand.startswith("+") or sum(ch.isdigit() for ch in cand) <= 11:
        return cand
    m = _TRAILING_US_PHONE.search(cand)
    return m.group(0).strip() if m else cand


def plausible_phone(raw: str) -> bool:
    """Phone numbers are written in groups of 2+ digits ("(626) 864-0090", "+44 20 7946 0958"); one-digit
    groups only appear right after a country code ("+33 1 23 45 67 89", "1 626 864 0090"). Runs of
    sizes or quantities ("10.5 11 11.5 12", "1 2 3 4 5 6 7 8 9") have one-digit groups elsewhere."""
    groups = re.findall(r"\d+", raw or "")
    if not groups:
        return False
    plus = (raw or "").lstrip().startswith("+")
    return all(len(g) >= 2 or (i == 0 and (plus or g == "1")) or (i == 1 and plus) for i, g in enumerate(groups))
MAP_HOST = re.compile(r"(//(www\.)?google\.[a-z.]+/maps|//maps\.google\.|//maps\.app\.goo\.gl/|//goo\.gl/maps|"
                      r"//g\.page/|//(www\.)?google\.[a-z.]+/.*[?&]cid=\d|//share\.google/)", re.I)
_VIDEO_HOST = re.compile(r"//(www\.)?(youtube\.com|youtube-nocookie\.com|youtu\.be|player\.vimeo\.com|"
                         r"vimeo\.com|fast\.wistia\.net|www\.loom\.com)/", re.I)
_HREFLANG = re.compile(r"^(x-default|[a-z]{2,3}(-[a-z]{4})?(-([a-z]{2}|\d{3}))?)$", re.I)


@dataclass
class ShellSignals:
    word_count: int
    script_count: int
    mount_empty: bool
    noscript_js: bool

    @property
    def looks_like_shell(self) -> bool:
        if self.word_count >= 80:
            return False
        return self.mount_empty or self.noscript_js or (self.script_count >= 3 and self.word_count < 30)



WIDTH_TEMPLATE = re.compile(r"\{width\}|%7Bwidth%7D", re.I)


def _fill_width_template(src: str, widths: str | None) -> str:
    """Shopify lazy-load themes write data-src="..._{width}x.jpg" and let a script pick the width; do the same."""
    if not WIDTH_TEMPLATE.search(src):
        return src
    choices = [int(w) for w in re.findall(r"\d+", widths or "")]
    width = min(choices, key=lambda w: abs(w - 800)) if choices else 800
    return WIDTH_TEMPLATE.sub(str(width), src)

def _clean(s: str | None) -> str:
    return _WS.sub(" ", s or "").strip()


def _attr(node: LexborNode, name: str) -> str | None:
    v = node.attributes.get(name)
    return v if v is not None else (None if name not in node.attributes else "")


def _int(v: str | None) -> int | None:
    if not v:
        return None
    m = re.match(r"\s*(\d+)", v)
    return int(m.group(1)) if m else None


def _rel_tokens(node: LexborNode) -> set[str]:
    return set((_attr(node, "rel") or "").lower().split())


def _in_svg(node: LexborNode) -> bool:
    p = node.parent
    while p is not None:
        if p.tag == "svg":
            return True
        p = p.parent
    return False



_LEADING_ZERO = re.compile(r'(:\s*)(0\d+)(\s*[,}\]])')
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")


def jsonld_syntax_detail(raw: str, e: json.JSONDecodeError) -> dict:
    """Where a JSON-LD block breaks, the offending line, and a fix we verified parses (when we can find one)."""
    lines = raw.splitlines() or [raw]
    line = lines[e.lineno - 1] if 0 < e.lineno <= len(lines) else ""
    start = max(0, e.colno - 80)
    out = {"error": e.msg, "line": e.lineno, "col": e.colno, "snippet": line[start:start + 160].strip()}
    for pattern, repl, how in (
            (_LEADING_ZERO, r'\1"\2"\3', "Put quotes around numbers that start with 0 (e.g. GTINs, SKUs, ZIP codes): "
                                         "JSON numbers can't have a leading zero."),
            (_TRAILING_COMMA, r"\1", "Remove the comma before the closing } or ]."),
    ):
        fixed = pattern.sub(repl, raw)
        if fixed != raw:
            try:
                json.loads(fixed)
            except json.JSONDecodeError:
                continue
            fixed_line = pattern.sub(repl, line)
            out.update({"fix": how, "fixed_snippet": fixed_line[start:start + 160].strip(), "fix_verified": True})
            return out
    if "control character" in e.msg:
        out["fix"] = "Escape line breaks and tabs inside text values (use \\n), or remove them."
    elif "Expecting" in e.msg:
        out["fix"] = ("Check the text around this position: an unescaped double quote inside a value, a missing comma "
                      "between properties, or an unquoted value. Validate the block at validator.schema.org.")
    else:
        out["fix"] = "Fix the JSON syntax at this position and re-test at validator.schema.org."
    return out

def _jsonld_walk(obj, out: list[dict], context=None) -> None:
    if isinstance(obj, list):
        for x in obj:
            _jsonld_walk(x, out, context)
    elif isinstance(obj, dict):
        ctx = obj.get("@context", context)
        if "@graph" in obj and isinstance(obj["@graph"], list):
            for x in obj["@graph"]:  # items in a @graph inherit its @context (Yoast, Rank Math)
                _jsonld_walk(x, out, ctx)
        else:
            out.append(obj if "@context" in obj or ctx is None else {"@context": ctx, **obj})


def _types(item: dict) -> list[str]:
    t = item.get("@type") or item.get("type")
    if isinstance(t, list):
        return [str(x) for x in t]
    return [str(t)] if t else []


def _inside(node: LexborNode, tags: tuple[str, ...], roles: tuple[str, ...] = ()) -> bool:
    """True when an ancestor is one of ``tags`` or has one of the ARIA ``roles``."""
    p = node.parent
    while p is not None:
        if p.tag in tags or (roles and (p.attributes or {}).get("role") in roles):
            return True
        p = p.parent
    return False



BREADCRUMB_SELECTORS = ('nav[aria-label*="readcrumb"]', '[class*="breadcrumb"]', '[id*="breadcrumb"]',
                        '[itemtype*="BreadcrumbList"]', '[typeof="BreadcrumbList"]', '[class*="Breadcrumb"]')

_CRUMB_SEP = re.compile(r"[›»>/|]")


def has_breadcrumb_trail(tree: LexborHTMLParser) -> bool:
    """A visible trail: a breadcrumb-named element (not <body>, whose classes often carry theme settings such as
    Squarespace's "show-breadcrumb") holding two or more links, or links separated by › / > / »."""
    for sel in BREADCRUMB_SELECTORS:
        for n in tree.css(sel):
            if n.tag in ("body", "html", "head", "script", "style", "meta", "link"):
                continue
            a = n.attributes or {}
            if a.get("aria-hidden") == "true" or "hidden" in a:
                continue
            links = n.css("a[href]")
            if len(links) >= 2 or (links and _CRUMB_SEP.search(_clean(n.text(deep=True)) or "")):
                return True
    return False


# Where an element sits: the site header, a menu, the main content, a sidebar, the footer or a hidden pop-up.
_HIDDEN, _NAV, _HEADER, _FOOTER, _ASIDE, _MAIN = 1, 2, 4, 8, 16, 32


def _own_flags(node: LexborNode, inherited: int) -> int:
    a = node.attributes or {}
    role, tag, nid = a.get("role"), node.tag, (a.get("id") or "").lower()
    f = inherited
    if tag == "dialog" or role == "dialog" or a.get("aria-hidden") == "true" or "hidden" in a:
        f |= _HIDDEN
    if tag in ("main", "article") or role == "main":
        f |= _MAIN
    in_main = f & _MAIN
    shopify_group = nid.startswith("shopify-section-sections--") or nid.startswith("shopify-section-")
    if not in_main and (tag == "header" or role == "banner"
                        or (shopify_group and ("header" in nid or "announcement" in nid))):
        f |= _HEADER
    if not in_main and (tag == "footer" or role == "contentinfo" or (shopify_group and "footer" in nid)):
        f |= _FOOTER
    if tag == "nav" or role == "navigation":
        f |= _NAV
    if tag == "aside" or role == "complementary":
        f |= _ASIDE
    return f


def _region(f: int) -> str:
    if f & _HIDDEN:
        return "pop-up or hidden element"
    if f & _FOOTER:
        return "site footer"
    if f & _HEADER:
        return "main menu" if f & _NAV else "site header"
    if f & _NAV:
        return "menu"
    if f & _ASIDE:
        return "sidebar"
    return "main content"


def locate_elements(tree: LexborHTMLParser) -> tuple[dict[int, dict], dict[int, dict], list[dict]]:
    """One pass in page order: region, nearest heading above and rough position of every link and image,
    plus the main content split into sections under their headings (to place text matches later)."""
    root = tree.body
    if root is None:
        return {}, {}, []
    flags: dict[int, int] = {}
    last_heading: dict[str, str | None] = {}
    links: dict[int, dict] = {}
    imgs: dict[int, dict] = {}
    sections: list[dict] = [{"heading": None, "text": []}]
    order: list[tuple[int, dict]] = []
    n = 0
    for node in root.traverse(include_text=True):
        parent = node.parent
        inherited = flags.get(parent.mem_id, 0) if parent is not None else 0
        if node.tag == "-text":
            if not inherited & (_HIDDEN | _NAV | _HEADER | _FOOTER | _ASIDE) and len(sections) <= 80:
                t = (node.text_content or "").strip()
                if t and parent is not None and parent.tag not in ("script", "style", "noscript", "template"):
                    sec = sections[-1]
                    if sum(len(x) for x in sec["text"]) < 4000:
                        sec["text"].append(t)
            continue
        f = _own_flags(node, inherited)
        flags[node.mem_id] = f
        n += 1
        region = _region(f)
        tag = node.tag
        if tag in ("h1", "h2", "h3", "h4") and not f & _HIDDEN:
            h = _clean(node.text(deep=True))[:120]
            if h:
                last_heading[region] = h
                if region == "main content":
                    sections.append({"heading": h, "text": []})
        elif tag == "a" and "href" in (node.attributes or {}):
            d = {"region": region, "section": last_heading.get(region)}
            links[node.mem_id] = d
            order.append((n, d))
        elif tag == "img":
            d = {"region": region, "section": last_heading.get(region)}
            imgs[node.mem_id] = d
            order.append((n, d))
    for idx, d in order:  # rough position by document order
        r = idx / max(n, 1)
        d["position"] = "near the top of the page" if r < 0.33 else "in the middle of the page" if r < 0.66 \
            else "near the bottom of the page"
    secs = [{"heading": s["heading"], "text": " ".join(s["text"])} for s in sections if s["text"]]
    return links, imgs, secs


def _img_loc(loc: dict | None, src: str, img: LexborNode) -> dict | None:
    if loc is None:
        return None
    alt = _attr(img, "alt") if "alt" in (img.attributes or {}) else None
    alt_part = f' alt="{alt[:60]}"' if alt is not None else " (no alt attribute)"
    return {**loc, "snippet": f'<img src=".../{filename_of(src)[:80]}"{alt_part}>'}


def where_text(sections: list[dict], needle: str) -> dict | None:
    """The main-content section that contains a piece of text (e.g. placeholder or repeated copy)."""
    flat = " ".join(needle.split()).lower()
    if not flat:
        return None
    # the snippet may start with a few words of the previous section, so try windows from its middle too
    probes = [flat[:60], flat[30:90], flat[-40:]]
    texts = [" ".join(s["text"].split()).lower() for s in sections]
    for probe in probes:
        if len(probe) < 12:
            continue
        for i, t in enumerate(texts):
            if probe in t:
                return {"region": "main content", "has_heading": bool(sections[i]["heading"]),
                        "section": sections[i]["heading"] or "top of the page, before the first heading",
                        "section_number": i + 1}
    return None

def _main_text(tree: LexborHTMLParser, body: LexborNode) -> str:
    """The page's own text: <main> (or role=main) when it holds real content, otherwise the body without
    the site header, footer, sidebars and menus. Menus, drawers, dialogs and hidden copies are always
    dropped, so template text (mega-menus on Shopify, theme chrome on WordPress) is not counted as content."""
    main = tree.css_first("main") or tree.css_first('[role="main"]')
    for n in body.css(CHROME):
        n.decompose()
    if main is not None:
        text = _clean(main.text(deep=True, separator=" "))
        if len(text.split()) >= 50:
            return text
    for n in body.css(PAGE_FRAME):
        if not _inside(n, ("article", "main"), ("main",)):
            n.decompose()
    return _clean(body.text(deep=True, separator=" "))


def parse_page(page: PageData, html: str, scope: SiteScope) -> ShellSignals:
    """Fill ``page`` from HTML. Returns signals used to decide whether to JS-render."""
    tree = LexborHTMLParser(html)
    for br in tree.css("br"):  # a line break separates words ("We<br>outperform" = "We outperform")
        br.replace_with(" ")
    url = page.final_url or page.url
    base = url
    for b in tree.css("base[href]"):
        nb = normalize_url(_attr(b, "href") or "", url)
        if nb:
            base = nb
        break

    # ------------------------------------------------------------- <head> signals
    titles = [t for t in tree.css("title") if not _in_svg(t)]
    page.title_count = len(titles)
    page.title = _clean(titles[0].text()) if titles else None

    descs: list[str] = []
    robots: list[str] = []
    for m in tree.css("meta"):
        name = (_attr(m, "name") or "").lower().strip()
        prop = (_attr(m, "property") or "").lower().strip()
        content = _attr(m, "content")
        if name == "description":
            descs.append(_clean(content))
        elif name in ("robots", "googlebot") and content:
            robots.append(content.strip() if name == "robots" else f"googlebot: {content.strip()}")
        elif name == "viewport":
            page.viewport = (content or "").strip()
        elif name == "author" and content:
            page.authors.append(_clean(content))
        elif (_attr(m, "http-equiv") or "").lower() == "refresh":
            page.meta_refresh = content
        if prop.startswith("og:") and content is not None:
            page.og.setdefault(prop[3:], _clean(content))
        if name.startswith("twitter:") and content is not None:
            page.twitter.setdefault(name[8:], _clean(content))
        if prop in ("article:published_time", "article:modified_time") and content:
            page.dates.setdefault(prop.split(":")[1], content.strip())
    page.description_count = len(descs)
    page.meta_description = descs[0] if descs else None
    page.meta_robots = ", ".join(robots) if robots else None

    page.canonicals = []
    page.hreflang = []
    for link in tree.css("link[rel]"):
        rels = _rel_tokens(link)
        href = _attr(link, "href")
        if "canonical" in rels:
            n = normalize_url(href or "", base)
            if n:
                page.canonicals.append(n)
            parent = link.parent
            while parent is not None and parent.tag not in ("head", "body"):
                parent = parent.parent
            if parent is not None and parent.tag == "body":
                page.canonical_in_body = True
        if "alternate" in rels and _attr(link, "hreflang"):
            n = normalize_url(href or "", base)
            page.hreflang.append({"lang": (_attr(link, "hreflang") or "").strip(), "href": n,
                                  "valid_code": bool(_HREFLANG.match((_attr(link, "hreflang") or "").strip()))})
        if "author" in rels and href:
            page.authors.append(href)
    page.canonical = page.canonicals[0] if page.canonicals else None

    html_node = tree.css_first("html")
    page.lang = (_attr(html_node, "lang") or "").strip() or None if html_node else None

    # ------------------------------------------------------------- structured data
    jsonld: list[dict] = []
    sd_errors: list[str] = []
    sd_syntax: list[dict] = []
    for s in tree.css("script"):
        stype = (_attr(s, "type") or "").strip().lower()
        if stype != "application/ld+json":
            continue
        raw = (s.text(deep=True) or "").strip()
        if not raw:
            sd_errors.append("Empty JSON-LD block")
            continue
        try:
            _jsonld_walk(json.loads(raw), jsonld)
        except json.JSONDecodeError as e:
            sd_errors.append(f"JSON-LD syntax error: {e.msg} (line {e.lineno}, col {e.colno})")
            sd_syntax.append(jsonld_syntax_detail(raw, e))
    microdata: list[dict] = []
    rdfa: list[dict] = []
    if "itemscope" in html or "typeof=" in html or "vocab=" in html:
        try:
            import extruct
            data = extruct.extract(html, base_url=url, syntaxes=["microdata", "rdfa"], uniform=True,
                                   errors="ignore")
            microdata = data.get("microdata", [])[:50]
            rdfa = [x for x in data.get("rdfa", []) if isinstance(x, dict) and x.get("@type")][:50]
        except Exception as e:  # extruct can choke on odd markup
            sd_errors.append(f"Microdata/RDFa parse error: {type(e).__name__}")
    page.structured_data = {
        "jsonld": jsonld[:100], "microdata": microdata, "rdfa": rdfa, "errors": sd_errors,
        "syntax": sd_syntax[:10],
        "types": sorted({t for item in jsonld + microdata + rdfa for t in _types(item)}),
    }
    for item in jsonld:
        for key in ("datePublished", "dateModified"):
            if isinstance(item.get(key), str):
                page.dates.setdefault(key, item[key])
        a = item.get("author")
        for x in (a if isinstance(a, list) else [a]):
            if isinstance(x, dict) and x.get("name"):
                page.authors.append(_clean(str(x["name"])))
            elif isinstance(x, str):
                page.authors.append(_clean(x))
        if any(t in ("LocalBusiness", "Organization") or t.endswith("Business") for t in _types(item)):
            nap = page.nap.setdefault("schema", {})
            for k in ("name", "telephone", "address"):
                if k in item and k not in nap:
                    nap[k] = item[k]

    # ------------------------------------------------------------- where things are on the page
    link_locs, img_locs, page.sections = locate_elements(tree)
    page.has_breadcrumb = has_breadcrumb_trail(tree)

    # ------------------------------------------------------------- links
    page.links = []
    https_page = url.startswith("https://")
    for a in tree.css("a[href]"):
        href = (_attr(a, "href") or "").strip()
        if href.lower().startswith("tel:"):
            page.nap.setdefault("tel_links", [])
            num = href[4:].strip()
            if num not in page.nap["tel_links"]:
                page.nap["tel_links"].append(num)
            continue
        target = normalize_url(href, base)
        if not target:
            continue
        anchor = _clean(a.text(deep=True))
        img_link = False
        if not anchor:
            img = a.css_first("img[alt]")
            if img is not None:
                anchor = _clean(_attr(img, "alt"))
                img_link = True
        if not anchor:
            anchor = _clean(_attr(a, "aria-label") or _attr(a, "title"))
        rels = _rel_tokens(a)
        loc = link_locs.get(a.mem_id)
        if loc is not None:
            inner = (anchor or "")[:60]
            if img_link or not inner:
                im = a.css_first("img")
                if im is not None:
                    inner = f'<img src=".../{filename_of(_attr(im, "src") or "")[:60]}" alt="{(_attr(im, "alt") or "")[:40]}">'
            loc = {**loc, "snippet": f'<a href="{href[:120]}">{inner}</a>'}
        page.links.append(LinkRec(target=target, anchor=anchor[:300], internal=scope.is_internal(target),
                                  nofollow="nofollow" in rels, sponsored="sponsored" in rels,
                                  ugc="ugc" in rels, image_link=img_link, loc=loc))

    # ------------------------------------------------------------- images
    page.images = []
    for i, img in enumerate(tree.css("img")):
        src = _attr(img, "src") or ""
        lazy_src = _attr(img, "data-src") or _attr(img, "data-lazy-src") or _attr(img, "data-original")
        if lazy_src and (not src or src.startswith("data:")):
            src = lazy_src
        if not src or src.startswith("data:"):
            continue
        src = _fill_width_template(src, _attr(img, "data-widths"))
        absrc = normalize_url(src, base)
        if not absrc:
            continue
        parent = img.parent
        modern = False
        if parent is not None and parent.tag == "picture":
            for s in parent.css("source[type]"):
                if (_attr(s, "type") or "").lower() in ("image/webp", "image/avif"):
                    modern = True
        in_link = False
        link_text_empty = False
        in_chrome = False
        p = img.parent
        while p is not None and p.tag not in ("body", "html"):
            if p.tag == "a" and not in_link:
                in_link = True
                link_text_empty = not (_clean(p.text(deep=True)) or _attr(p, "aria-label") or _attr(p, "title"))
            pa = p.attributes or {}
            if (p.tag in ("nav", "header", "dialog", "details") or pa.get("role") in ("navigation", "dialog", "banner")
                    or pa.get("aria-hidden") == "true" or "hidden" in pa):
                in_chrome = True
            if p.tag in ("main", "article") or pa.get("role") == "main":
                break
            p = p.parent
        page.images.append(ImageRec(
            src=absrc, alt=_attr(img, "alt") if "alt" in img.attributes else None,
            filename=filename_of(absrc), width_attr=_int(_attr(img, "width")),
            height_attr=_int(_attr(img, "height")), loading=(_attr(img, "loading") or None),
            position=i, has_srcset=bool(_attr(img, "srcset") or _attr(img, "data-srcset")),
            modern_source=modern, in_link=in_link, link_text_empty=link_text_empty, in_chrome=in_chrome,
            loc=_img_loc(img_locs.get(img.mem_id), absrc, img)))

    # ------------------------------------------------------------- mixed content & resources
    page.mixed_content = []
    page.resources = []
    resource_nodes = [("img", "src"), ("script", "src"), ("iframe", "src"), ("video", "src"),
                      ("audio", "src"), ("source", "src"), ("embed", "src"), ("object", "data")]
    for tag, attr in resource_nodes:
        for n in tree.css(f"{tag}[{attr}]"):
            r = normalize_url(_attr(n, attr) or "", base)
            if not r:
                continue
            if https_page and r.startswith("http://"):
                page.mixed_content.append(r)
            if tag == "script" and scope.is_internal(r):
                page.resources.append(r)
    for link in tree.css("link[href]"):
        if "stylesheet" in _rel_tokens(link):
            r = normalize_url(_attr(link, "href") or "", base)
            if r:
                if https_page and r.startswith("http://"):
                    page.mixed_content.append(r)
                if scope.is_internal(r):
                    page.resources.append(r)
    page.embeds, page.map_embeds = [], []
    for n in tree.css("iframe"):
        u = normalize_url(_attr(n, "src") or _attr(n, "data-src") or "", base)
        if u and _VIDEO_HOST.search(u) and u not in page.embeds:
            page.embeds.append(u)
        elif u and MAP_HOST.search(u) and u not in page.map_embeds:
            page.map_embeds.append(u)
    page.has_article_tag = tree.css_first("article") is not None
    page.mixed_content = sorted(set(page.mixed_content))[:100]
    page.resources = sorted(set(page.resources))[:100]

    # ------------------------------------------------------------- headings
    page.headings = []
    for h in tree.css("h1, h2, h3, h4, h5, h6"):
        attrs = h.attributes
        if "hidden" in attrs or SR_ONLY.search(attrs.get("class") or ""):
            continue  # screen-reader-only labels ("Post navigation") are not part of the visible outline
        if (_inside(h, ("footer", "nav", "aside", "dialog"), ("contentinfo", "navigation", "complementary", "dialog"))
                and not _inside(h, ("article", "main"), ("main",))):
            continue  # footer/menu/sidebar headings belong to the site template, not this page's outline
        page.headings.append((int(h.tag[1]), _clean(h.text(deep=True))[:300]))

    # ------------------------------------------------------------- byline / address heuristics
    for sel in ('[rel="author"]', '[itemprop="author"]', ".author", ".byline", '[class*="byline"]'):
        for n in tree.css(sel)[:3]:
            t = _clean(n.text(deep=True))
            if t and len(t) < 120:
                page.authors.append(t)
    for t in tree.css("time[datetime]")[:3]:
        page.dates.setdefault("time_element", (_attr(t, "datetime") or "").strip())
    addr = tree.css_first("address")
    if addr is not None:
        page.nap["address_element"] = _clean(addr.text(deep=True))[:300]
    page.authors = list(dict.fromkeys(a for a in page.authors if a))[:10]

    # ------------------------------------------------------------- shell signals, visible text
    script_count = len(tree.css("script[src]"))
    mount_empty = False
    for mid in MOUNT_IDS:
        n = tree.css_first(f"#{mid}")
        if n is not None and not _clean(n.text(deep=True)):
            mount_empty = True
    noscript_js = any("javascript" in (n.text(deep=True) or "").lower() for n in tree.css("noscript"))

    tree.strip_tags(STRIP_FOR_TEXT)
    body = tree.body
    full_text = _clean(body.text(deep=True, separator=" ")) if body is not None else ""
    text = _main_text(tree, body) if body is not None else ""
    page.text = text
    words = tokens(text)
    page.word_count = len(words)
    page.content_hash = content_hash(text) if text else None
    page.simhash = simhash(text) if text else None
    cands = [_trim_phone(m.group(1).strip()) for m in _PHONE.finditer(full_text)]  # phones often sit in the footer
    phones = {c for c in cands if 9 <= sum(ch.isdigit() for ch in c) <= 15 and plausible_phone(c)}
    if phones:
        page.nap["text_phones"] = sorted(phones)[:5]
    streets = list(dict.fromkeys(m.group(0).strip() for m in STREET.finditer(full_text)))  # footer addresses too
    if streets:
        page.nap["text_streets"] = streets[:3]

    return ShellSignals(word_count=page.word_count, script_count=script_count,
                        mount_empty=mount_empty, noscript_js=noscript_js)
