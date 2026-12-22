"""The files that come with a PMC article's XML (its figure images), from the PMC Open Access dataset on AWS.
Fetching by PMC ID gives the XML alone; with these files it is read like an uploaded article package."""
import logging
import os
import posixpath
import re
import xml.etree.ElementTree as ET

import requests

from src.fetcher.archive import FIGURE_EXT

logger = logging.getLogger(__name__)

_BUCKET = os.getenv("PMC_OA_URL", "https://pmc-oa-opendata.s3.amazonaws.com")
_TIMEOUT = int(os.getenv("PMC_OA_TIMEOUT", "30"))
_HEADERS = {"User-Agent": os.getenv("BSP_USER_AGENT", "bio-semantic-parser/1.0")}
_ENABLED = os.getenv("PMC_OA_FILES", "true").lower() == "true"


def pmc_id(xml: bytes) -> str:
    """The article's PMC ID from its <article-id> ('PMC9454421'), or ''."""
    m = re.search(rb'<article-id[^>]*pub-id-type="(?:pmc|pmcid)"[^>]*>\s*(?:PMC)?(\d+)\s*<', xml or b"")
    return f"PMC{m.group(1).decode()}" if m else ""


def _stem(name: str) -> str:
    base = posixpath.basename(name).lower()
    return base.rsplit(".", 1)[0] if "." in base else base


def _graphics(xml: bytes) -> set:
    """Stems of the files the XML's <graphic> elements point to."""
    return {_stem(h.decode()) for h in re.findall(rb'<graphic[^>]*?href="([^"]+)"', xml or b"")}


def _keys(prefix: str) -> list:
    r = requests.get(_BUCKET, params={"list-type": "2", "prefix": prefix}, headers=_HEADERS, timeout=_TIMEOUT)
    r.raise_for_status()
    return [k.text for k in ET.fromstring(r.content).iter() if k.tag.endswith("Key") and k.text]


def package_files(xml: bytes) -> list:
    """(name, bytes) of the image files the article's XML refers to, from its latest version in the dataset.
    Empty when the XML is not a PMC article, has no graphics, is not Open Access, or the dataset is unreachable."""
    pmcid, wanted = pmc_id(xml), _graphics(xml)
    if not (_ENABLED and pmcid and wanted):
        return []
    try:
        keys = _keys(f"{pmcid}.")
        versions = {k.split("/")[0] for k in keys}
        if not versions:
            return []
        latest = max(versions, key=lambda v: int(v.rsplit(".", 1)[-1]) if v.rsplit(".", 1)[-1].isdigit() else 0)
        files = []
        for key in keys:
            name = key.split("/", 1)[-1]
            if key.startswith(latest + "/") and name.lower().endswith(FIGURE_EXT) and _stem(name) in wanted:
                r = requests.get(f"{_BUCKET}/{key}", headers=_HEADERS, timeout=_TIMEOUT)
                r.raise_for_status()
                files.append((name, r.content))
        logger.info("PMC OA: %d of %d image file(s) for %s", len(files), len(wanted), pmcid)
        return files
    except Exception as e:
        logger.warning("PMC OA files unavailable for %s: %s", pmcid, e)
        return []
