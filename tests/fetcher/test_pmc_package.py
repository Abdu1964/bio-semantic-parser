"""XML fetched alone by PMC ID gets its figure images from the PMC Open Access dataset."""
from src.fetcher import pmc_package as P
from src.figures import extract_figures

XML = (b'<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>'
       b'<article-id pub-id-type="pmc">PMC123</article-id></article-meta></front><body>'
       b'<fig id="f1"><label>Figure 1</label><caption><p>IL6 rises.</p></caption>'
       b'<graphic xlink:href="paper-g001"/></fig></body></article>')

LISTING = (b'<ListBucketResult><Contents><Key>PMC123.1/paper-g001.jpg</Key></Contents>'
           b'<Contents><Key>PMC123.2/paper-g001.jpg</Key></Contents>'
           b'<Contents><Key>PMC123.2/PMC123.2.xml</Key></Contents>'
           b'<Contents><Key>PMC123.2/supp-table.jpg</Key></Contents></ListBucketResult>')


class _R:
    def __init__(self, content): self.content = content
    def raise_for_status(self): pass


def test_images_from_the_latest_version(monkeypatch):
    got = []
    def get(url, params=None, **k):
        got.append(url)
        return _R(LISTING if params else b"jpg-bytes:" + url.encode())
    monkeypatch.setattr(P.requests, "get", get)
    files = P.package_files(XML)
    assert [n for n, _ in files] == ["paper-g001.jpg"] and b"PMC123.2/paper-g001.jpg" in files[0][1]
    figs = extract_figures(XML, "PMC123.xml", "application/xml", files)
    assert len(figs) == 1 and figs[0].image and figs[0].caption == "IL6 rises."


def test_no_pmc_id_or_unreachable_dataset_gives_no_files(monkeypatch):
    assert P.package_files(XML.replace(b"pmc", b"doi")) == []
    def fail(*a, **k): raise OSError("offline")
    monkeypatch.setattr(P.requests, "get", fail)
    assert P.package_files(XML) == []
    assert len(extract_figures(XML, "PMC123.xml", "application/xml")) == 1     # captions still read
