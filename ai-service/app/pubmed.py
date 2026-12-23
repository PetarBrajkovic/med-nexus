import asyncio
import os
import re
from itertools import batched
from time import monotonic
from xml.etree import ElementTree as ET

import httpx

from .schemas import FetchResponse, PubmedDocument, ResolveByPmids, ResolveByQuery

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"


class PubmedUnavailable(Exception):
    pass


class InvalidInput(Exception):
    pass


def valid_pmid(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value) is not None


def unique_pmids(pmids: list[str]) -> list[str]:
    if not all(map(valid_pmid, pmids)):
        raise InvalidInput("Expected positive decimal PMIDs")
    return list(dict.fromkeys(pmids))


class PubmedClient:
    def __init__(self, http: httpx.AsyncClient):
        self.http = http
        self.params = {
            "db": "pubmed",
            "tool": os.getenv("NCBI_TOOL", "").strip() or "mednexus",
            "email": os.getenv("NCBI_EMAIL", "").strip(),
        }
        key = os.getenv("NCBI_API_KEY", "").strip()
        if key:
            self.params["api_key"] = key
        self.interval = 1 / (10 if key else 3)
        self.next_request = 0.0
        self.lock = asyncio.Lock()

    async def _post(self, utility: str, **params) -> httpx.Response:
        if not self.params["email"]:
            raise PubmedUnavailable("Set NCBI_EMAIL before using PubMed")
        async with self.lock:
            delay = self.next_request - monotonic()
            while delay > 0:
                await asyncio.sleep(delay)
                delay = self.next_request - monotonic()
            self.next_request = monotonic() + self.interval
        try:
            response = await self.http.post(
                f"{EUTILS}{utility}.fcgi", data=self.params | params
            )
            if response.status_code in (400, 422):
                raise InvalidInput("PubMed rejected the request")
            response.raise_for_status()
            return response
        except (httpx.HTTPError, TimeoutError) as exc:
            raise PubmedUnavailable("PubMed is unavailable") from exc

    async def _xml(self, utility: str, root_tag: str, **params) -> ET.Element:
        response = await self._post(utility, retmode="xml", **params)
        try:
            root = ET.fromstring(response.content)
        except (ET.ParseError, LookupError) as exc:
            raise PubmedUnavailable("Invalid PubMed XML") from exc
        if root.tag != root_tag or root.find(".//ERROR") is not None:
            raise PubmedUnavailable("Unexpected PubMed response")
        return root

    async def resolve(self, request: ResolveByQuery | ResolveByPmids) -> list[str]:
        if isinstance(request, ResolveByQuery):
            return await self._search(request.query, request.max_results or 100)

        seeds = unique_pmids(request.pmids)
        if not request.similar_per_pmid:
            return seeds

        result = seeds.copy()
        for batch in batched(seeds, 200):
            root = await self._xml(
                "elink",
                "eLinkResult",
                dbfrom="pubmed",
                id=list(batch),
                linkname="pubmed_pubmed",
            )
            by_seed = {
                link.findtext("IdList/Id"): link for link in root.findall("LinkSet")
            }
            for seed in batch:
                if seed not in by_seed:
                    raise PubmedUnavailable("Incomplete PubMed links")
                result.extend(neighbors(by_seed[seed], seed, request.similar_per_pmid))
        return list(dict.fromkeys(result))

    async def _search(self, query: str, limit: int) -> list[str]:
        response = await self._post("esearch", term=query, retmax=limit, retmode="json")
        try:
            result = response.json()["esearchresult"]
        except (ValueError, KeyError, TypeError) as exc:
            raise PubmedUnavailable("Invalid PubMed search response") from exc
        if not isinstance(result, dict):
            raise PubmedUnavailable("Invalid PubMed search response")
        errors = result.get("errorlist", {})
        if not isinstance(errors, dict):
            raise PubmedUnavailable("Invalid PubMed search response")
        if any(errors.values()):
            raise InvalidInput("PubMed rejected the search query")
        ids = result.get("idlist")
        if not isinstance(ids, list) or not all(map(valid_pmid, ids)):
            raise PubmedUnavailable("Invalid PubMed search IDs")
        return list(dict.fromkeys(ids))[:limit]

    async def fetch(self, pmids: list[str]) -> FetchResponse:
        requested = unique_pmids(pmids)
        root = await self._xml(
            "efetch", "PubmedArticleSet", id=",".join(requested), rettype="abstract"
        )
        documents = {}
        for record in root:
            document = parse_document(record)
            documents[document.pmid] = document
        return FetchResponse(
            documents=[documents[i] for i in requested if i in documents],
            missing=[i for i in requested if i not in documents],
        )


def neighbors(link_set: ET.Element, seed: str, limit: int) -> list[str]:
    result = {}
    for link in link_set.iterfind("LinkSetDb[LinkName='pubmed_pubmed']/Link/Id"):
        if not valid_pmid(link.text):
            raise PubmedUnavailable("Invalid PubMed link")
        if link.text != seed:
            result[link.text] = None
        if len(result) == limit:
            break
    return list(result)


def text(element: ET.Element | None) -> str:
    return "".join(element.itertext()).strip() if element is not None else ""


def parse_document(record: ET.Element) -> PubmedDocument:
    if record.tag == "PubmedBookArticle":
        article = record.find("BookDocument")
        pmid = record.findtext("BookDocument/PMID")
        date = "Book/PubDate/"
    else:
        article = record.find("MedlineCitation/Article")
        pmid = record.findtext("MedlineCitation/PMID")
        date = "Journal/JournalIssue/PubDate/"
    if not valid_pmid(pmid) or article is None:
        raise PubmedUnavailable("Incomplete PubMed article")

    sections = []
    for section in article.findall("Abstract/AbstractText"):
        label = section.get("Label")
        content = text(section)
        if content:
            sections.append(f"{label}: {content}" if label else content)

    year = article.findtext(date + "Year") or article.findtext(date + "MedlineDate")
    match = re.search(r"\b[0-9]{4}\b", year or "")

    authors = []
    for author in article.findall("AuthorList/Author"):
        surname = author.findtext("LastName", "")
        initials = author.findtext("Initials", "")
        name = author.findtext("CollectiveName") or f"{surname} {initials}".strip()
        if name:
            authors.append(name)

    return PubmedDocument(
        pmid=pmid,
        title=text(article.find("ArticleTitle")) or text(article.find("Book/BookTitle")),
        abstract="\n".join(sections) or None,
        journal=article.findtext("Journal/Title"),
        year=int(match[0]) if match else None,
        authors=authors,
        mesh_terms=[
            text(term)
            for term in record.findall("MedlineCitation/MeshHeadingList/MeshHeading/DescriptorName")
        ],
    )
