"""URL normalization and site-scope helpers."""
from __future__ import annotations

import posixpath
import re
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit, urlunsplit

NON_PAGE_EXTENSIONS = {
    # images
    "jpg", "jpeg", "png", "gif", "webp", "avif", "svg", "ico", "bmp", "tif", "tiff",
    # documents / archives
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "zip", "gz", "rar", "7z", "tar", "csv",
    # media
    "mp3", "mp4", "m4a", "mov", "avi", "webm", "wav", "ogg",
    # code / fonts
    "css", "js", "mjs", "json", "xml", "txt", "woff", "woff2", "ttf", "otf", "eot", "map",
}

_DEFAULT_PORTS = {"http": 80, "https": 443}
_HOST = re.compile(r"^[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?)*$")
_SAFE_PATH = "/%:@!$&'()*+,;=-._~"
_SAFE_QUERY = "/?%:@!$&'()*+,;=-._~"


def ensure_scheme(raw: str) -> str:
    raw = raw.strip()
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw):
        raw = "https://" + raw.lstrip("/")
    return raw


def normalize_url(url: str, base: str | None = None) -> str | None:
    """Absolute, canonical-ish form used as the identity of a URL in the Site Model.

    Lowercases scheme and host, drops default ports and fragments, makes the empty path
    "/", resolves dot segments and normalizes percent-encoding. Query strings are kept
    as-is (order matters to some servers). Returns None for non-http(s) URLs.
    """
    if not url:
        return None
    url = url.strip()
    if base:
        try:
            url = urljoin(base, url)
        except ValueError:
            return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    elif not _HOST.match(host):
        return None
    netloc = host if port in (None, _DEFAULT_PORTS[scheme]) else f"{host}:{port}"
    path = parts.path or "/"
    trailing = path.endswith("/")
    path = posixpath.normpath(path)
    if path == ".":
        path = "/"
    if not path.startswith("/"):
        path = "/" + path
    if path.startswith("//"):
        path = "/" + path.lstrip("/")
    if trailing and not path.endswith("/"):
        path += "/"
    path = quote(unquote(path), safe=_SAFE_PATH)
    query = quote(unquote(parts.query), safe=_SAFE_QUERY) if parts.query else ""
    return urlunsplit((scheme, netloc, path, query, ""))


def is_public_style_host(host: str) -> bool:
    """A host a user would type for a website: has a dot, or is an IP literal / localhost."""
    return "." in host or host == "localhost" or host.startswith("[")


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def site_key(host: str) -> str:
    """Rate-limit key: www and non-www count as the same site."""
    return host[4:] if host.startswith("www.") else host


def toggle_www(host: str) -> str:
    return host[4:] if host.startswith("www.") else "www." + host


def origin_of(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}"


def path_extension(url: str) -> str:
    path = urlsplit(url).path
    last = path.rsplit("/", 1)[-1]
    return last.rsplit(".", 1)[-1].lower() if "." in last else ""


# links that perform an action rather than lead to a page (comment replies, share buttons, carts, logins)
ACTION_QUERY_KEYS = {"replytocom", "share", "add-to-cart", "add_to_cart", "add-to-wishlist", "add_to_wishlist",
                     "action", "like_comment", "print", "redirect_to", "unapproved", "moderation-hash"}
ACTION_PATH = re.compile(r"/(wp-login\.php|wp-admin|cart|checkout|account/login|account/register|my-account|"
                         r"customer_authentication|login|logout|signin|sign-in|feed)(/|$)|/cart/add|/comment-page-\d+|"
                         r"^/cdn-cgi/", re.I)  # Cloudflare's email-protection and challenge endpoints


def is_action_url(url: str) -> bool:
    parts = urlsplit(url)
    keys = {k.lower() for k in parse_qs(parts.query, keep_blank_values=True)}
    return bool(keys & ACTION_QUERY_KEYS) or bool(ACTION_PATH.search(parts.path or ""))


FACET_KEYS = {"sort_by", "sort", "orderby", "order", "view", "grid", "filter", "q", "_pos", "_sid", "_ss",
              # WooCommerce theme view switches (WoodMart, Flatsome...): same products, another layout
              "shop_view", "per_row", "per_page", "product_view", "min_price", "max_price"}
SCOPED_PRODUCT = re.compile(r"^/collections/[^/]+/products/[^/]+/?$", re.I)


def is_facet_url(url: str) -> bool:
    """Sort/filter/search-tracking variants of a listing (?sort_by=, ?filter.v.price=, ?_pos=…)."""
    keys = {k.lower() for k in parse_qs(urlsplit(url).query, keep_blank_values=True)}
    return bool(keys) and all(k in FACET_KEYS or k.startswith("filter.") or k.startswith("filter_") for k in keys)


def is_scoped_product_url(url: str) -> bool:
    """Shopify's /collections/<c>/products/<p>: the same page as /products/<p> (canonicalised there)."""
    return bool(SCOPED_PRODUCT.match(urlsplit(url).path or ""))


SHOP_TRACKING = {"_pos", "_sid", "_ss", "_psq", "_fid"}  # Shopify search/recommendation click tracking


def is_duplicate_product_url(url: str) -> bool:
    """Another address for a product page that canonicalises to /products/<p>: the collection-scoped path,
    a ?variant= selection, or a link carrying Shopify's click-tracking parameters."""
    if is_scoped_product_url(url):
        return True
    parts = urlsplit(url)
    q = parse_qs(parts.query, keep_blank_values=True)
    if set(q) & SHOP_TRACKING:
        return True
    return "variant" in q and "/products/" in (parts.path or "")


PAGINATION = re.compile(r"/page/\d+/?$|/p/\d+/?$", re.I)


def is_pagination(url: str) -> bool:
    """Page 2, 3, … of a listing (blog index, category, search results)."""
    parts = urlsplit(url)
    q = parse_qs(parts.query)
    # page/paged/pg, and Webflow's "<collection-id>_page" parameters
    return bool(PAGINATION.search(parts.path or "")) or any(
        (k.lower() in ("page", "paged", "pg") or k.lower().endswith("_page")) and v and v[0].isdigit() and v[0] != "1"
        for k, v in q.items())


def is_first_page_param(url: str) -> bool:
    """?page=1 / ?xyz_page=1: the same content as the listing without the parameter."""
    q = parse_qs(urlsplit(url).query)
    return any((k.lower() in ("page", "paged", "pg") or k.lower().endswith("_page")) and v and v[0] == "1"
               for k, v in q.items())


def looks_like_page(url: str) -> bool:
    return path_extension(url) not in NON_PAGE_EXTENSIONS


def filename_of(url: str) -> str:
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1])


class SiteScope:
    """Decides which hosts are 'internal' for a crawl."""

    def __init__(self, host: str, include_subdomains: bool = False):
        self.host = host.lower()
        self.hosts = {self.host, toggle_www(self.host)}
        self.root = site_key(self.host)
        self.include_subdomains = include_subdomains

    def is_internal(self, url: str) -> bool:
        h = host_of(url)
        if h in self.hosts:
            return True
        return self.include_subdomains and h.endswith("." + self.root)


def template_key(url: str) -> str:
    """Rough page-template signature from the path shape.

    /blog/my-post -> /blog/*      /products/123/red -> /products/*/*      / -> /
    """
    path = urlsplit(url).path
    segs = [s for s in path.split("/") if s]
    if not segs:
        return "/"
    head = segs[0] if not re.search(r"\d{3,}", segs[0]) else "*"
    return "/" + "/".join([head] + ["*"] * (len(segs) - 1))
