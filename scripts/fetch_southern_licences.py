"""Archive the two southern-block licences and their binding evidence (Task 18).

Run from the repository root:

    python scripts/fetch_southern_licences.py            # fetch and archive
    python scripts/fetch_southern_licences.py --check    # verify, exit 1 on drift

Writes, under `data/aerial/sources/licences/`:

    au_qld_ccby40@<date>.txt / .json     the CC BY 4.0 legal code + sha256
    uy_ideuy_lda@<date>.txt  / .json     the Uruguayan instrument + sha256

and, under `data/aerial/sources/evidence/`:

    ev_au_qld_ccby_grant_01.json         the CC BY 4.0 clause that GRANTS the
                                         rights, quoted from the archived deed
    ev_au_qld_ccby_01.json / .txt        the CKAN record that BINDS Queensland's
                                         basemap service to CC-BY-4.0
    ev_au_qld_planet_01.json / .txt      the service's own copyrightText and the
                                         catalogue measurement behind the filter
    ev_uy_ideuy_grant_01.json            the Autorización clause that GRANTS the
                                         rights, quoted from the archived PDF
    ev_uy_ideuy_lda_01.json / .txt       the CKAN record that BINDS IDEuy's
                                         ortho to the Uruguayan licence

GRANT AND BINDING ARE TWO DIFFERENT FACTS AND GET TWO DIFFERENT RECORDS
-----------------------------------------------------------------------
A CC BY 4.0 legal code is the same document for every dataset on Earth. It
says what the grant IS; it says nothing about whether Queensland made it. A
CKAN `license_id` field says who applied the licence; it grants nothing.

This project has already been caught conflating the two twice - Austria's
rights once cited a watermark probe, and BKG's once cited a product page that
established the binding but not the grant. Its settled rule is written into
the `de_bkg_dlde_by20` comment: rights cite the INSTRUMENT, and the binding
evidence is cited on the SOURCE. `test_no_allow_right_cites_evidence_
belonging_to_another_licence` enforces it by requiring an allow-right's quote
to appear in its own licence's archived text.

So each of these two licences gets a `_grant_` record whose quote is verbatim
from the archived instrument and is cited under `rights`, and a binding record
cited on the transport. Uruguay's binding is the stronger of the two: the CKAN
record's `license_url` is the archived PDF itself, not a portal page that
merely mentions it.

THE URUGUAYAN INSTRUMENT IS A PDF
---------------------------------
`LicenceStore.verify` hashes the archived TEXT as UTF-8, so what the store
holds and what `text_sha256` records is the extracted text. The PDF's own byte
digest is recorded on the evidence record and in the registry note, because
that is the durable identity of the document as the provider publishes it:

    ee78c585910e1222af58f2c1ccb0a21a1492e01b84cecfaf09b03c4059e54497
    155,676 B, PDF 1.5, one page, fetched 2026-08-03

Both digests are asserted by `--check`, so a re-issued PDF surfaces as a diff
rather than as a licence that quietly changed underneath a published corpus.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import certifi
import requests

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

LICENCE_ROOT = Path("data/aerial/sources/licences")
EVIDENCE_ROOT = Path("data/aerial/sources/evidence")
RETRIEVED_ON = "2026-08-03"

QLD_SNAPSHOT_ID = f"au_qld_ccby40@{RETRIEVED_ON}"
UY_SNAPSHOT_ID = f"uy_ideuy_lda@{RETRIEVED_ON}"

CC_BY_40_LEGALCODE_URL = "https://creativecommons.org/licenses/by/4.0/legalcode.txt"

QLD_CKAN_URL = ("https://www.data.qld.gov.au/api/3/action/package_show"
                "?id=queensland-imagery-latest-state-program-public-basemap-service")
QLD_SERVICE_URL = ("https://spatial-img.information.qld.gov.au/arcgis/rest/services/"
                   "Basemaps/LatestStateProgram_AllUsers/ImageServer?f=json")

UY_LICENCE_PDF_URL = (
    "https://www.gub.uy/agencia-gobierno-electronico-sociedad-informacion-"
    "conocimiento/sites/agencia-gobierno-electronico-sociedad-informacion-"
    "conocimiento/files/documentos/publicaciones/licencia_de_datos_abiertos_0.pdf")
UY_CKAN_URL = ("https://catalogodatos.gub.uy/api/3/action/package_show"
               "?id=ide-ortoimagen-mdt-de-cobertura-nacional")

#: The PDF as the provider publishes it. Recorded so a re-issue is a diff.
UY_PDF_SHA256 = "ee78c585910e1222af58f2c1ccb0a21a1492e01b84cecfaf09b03c4059e54497"
UY_PDF_BYTES = 155_676

# Some government portals answer 406 to the python-requests default agent -
# the same reason `fetch_admin_boundaries` sets one. These are public
# documents and this is the only way to archive them non-interactively.
HEADERS = {"User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")}


#: gub.uy intermittently drops the TLS connection mid-handshake
#: (`SSLEOFError: EOF occurred in violation of protocol`), measured 2026-08-03
#: at roughly one attempt in three; the very next request succeeds and returns
#: the byte-identical PDF. Retried rather than worked around, because the
#: digest assertion below is what decides whether the licence changed and a
#: transport flake must not be able to look like a licence change.
_ATTEMPTS = 4


def _get(url: str) -> bytes:
    last: Exception | None = None
    for _ in range(_ATTEMPTS):
        try:
            resp = requests.get(url, timeout=600, verify=certifi.where(),
                                headers=HEADERS)
            resp.raise_for_status()
            return resp.content
        except requests.exceptions.SSLError as exc:
            last = exc
    raise SystemExit(f"{url}: {_ATTEMPTS} attempts all failed with {last}")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def archive_licence(snapshot_id: str, url: str, text: str) -> str:
    """Same shape as `fetch_strata_layers.archive_licence`, deliberately."""
    LICENCE_ROOT.mkdir(parents=True, exist_ok=True)
    digest = _sha256_text(text)
    (LICENCE_ROOT / f"{snapshot_id}.txt").write_text(text, encoding="utf-8")
    (LICENCE_ROOT / f"{snapshot_id}.json").write_text(
        json.dumps({"snapshot_id": snapshot_id, "source_url": url,
                    "retrieved_on": RETRIEVED_ON, "sha256": digest},
                   indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return digest


#: The CC BY 4.0 operative grant, quoted verbatim from section 2(a)(1) of the
#: legal code archived as the Queensland licence snapshot. This - not the CKAN
#: field - is the text that GRANTS reproduction, adaptation and commercial use,
#: and it is what the registry's `allow` rights cite.
CC_BY_40_GRANT_QUOTE = (
    "the Licensor hereby grants You a worldwide, royalty-free,\n"
    "          non-sublicensable, non-exclusive, irrevocable license to\n"
    "          exercise the Licensed Rights in the Licensed Material to:\n\n"
    "            a. reproduce and Share the Licensed Material, in whole or\n"
    "               in part; and\n\n"
    "            b. produce, reproduce, and Share Adapted Material.")

#: The Uruguayan grant, quoted verbatim from the archived instrument's
#: Autorización clause. Kept as the extracted text spells it, trailing spaces
#: and all, because a quote that has been tidied is a quote that no longer
#: matches its own archive.
UY_GRANT_QUOTE = (
    "Autorización. Los datos abiertos y los metadatos abiertos proporcionados, para uso \n"
    "comercial y no comercial podrán ser:  \n"
    "- enajenados, reproducidos, distribuidos, publicados, traducidos, adaptados, \n"
    "transformados, comunicados o puestos a disposición del público mediante \n"
    "cualquier forma o procedimiento;  ")


def write_evidence(evidence_id: str, url: str, quote: str, sha256: str,
                   archived_path: str) -> None:
    """An evidence record pointing at an archive somebody else wrote.

    Used for the two `_grant_` records, whose archive is the LICENCE snapshot -
    the instrument itself - rather than a private copy. Two files holding the
    same instrument would be two files that can drift.
    """
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_ROOT / f"{evidence_id}.json").write_text(
        json.dumps({"evidence_id": evidence_id, "url": url, "quote": quote,
                    "retrieved_on": RETRIEVED_ON, "sha256": sha256,
                    "archived_path": archived_path},
                   indent=2, sort_keys=True) + "\n", encoding="utf-8")


def archive_evidence(evidence_id: str, url: str, quote: str, text: str) -> str:
    """An evidence record plus the archive its quote must appear verbatim in.

    The quote is checked against the archive here rather than trusted, because
    a quote that is not in its own archive is a citation of something nobody
    can check - the exact defect the registry's own comments record having been
    caught twice before.
    """
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    if quote not in text:
        raise SystemExit(
            f"{evidence_id}: the quote does not appear verbatim in the text "
            f"fetched from {url}; refusing to write an uncheckable citation")
    archived = EVIDENCE_ROOT / f"{evidence_id}.txt"
    archived.write_text(text, encoding="utf-8")
    digest = _sha256_text(text)
    (EVIDENCE_ROOT / f"{evidence_id}.json").write_text(
        json.dumps({"evidence_id": evidence_id, "url": url, "quote": quote,
                    "retrieved_on": RETRIEVED_ON, "sha256": digest,
                    "archived_path": str(archived)},
                   indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return digest


def pdf_to_text(blob: bytes) -> str:
    import io

    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(blob))
    return "\n".join(page.extract_text() for page in reader.pages)


# --- the two licences --------------------------------------------------------
def build_queensland() -> dict:
    deed = _get(CC_BY_40_LEGALCODE_URL).decode("utf-8")
    licence_sha = archive_licence(QLD_SNAPSHOT_ID,
                                  "https://creativecommons.org/licenses/by/4.0/",
                                  deed)
    if CC_BY_40_GRANT_QUOTE not in deed:
        raise SystemExit(
            "the CC BY 4.0 legal code no longer contains section 2(a)(1) as "
            "quoted; the grant evidence must be re-derived by hand")
    write_evidence("ev_au_qld_ccby_grant_01",
                   "https://creativecommons.org/licenses/by/4.0/legalcode.txt",
                   CC_BY_40_GRANT_QUOTE, licence_sha,
                   str(LICENCE_ROOT / f"{QLD_SNAPSHOT_ID}.txt"))

    ckan_raw = _get(QLD_CKAN_URL).decode("utf-8")
    ckan = json.loads(ckan_raw)["result"]
    # Re-serialised, not raw: CKAN's own key order is not stable across
    # requests, and an evidence archive whose digest changes for that reason
    # is an archive nobody can verify.
    ckan_text = json.dumps(ckan, indent=2, sort_keys=True, ensure_ascii=False)
    for field, expected in (("license_id", "CC-BY-4.0"),
                            ("license_title", "Creative Commons Attribution 4.0"),
                            ("isopen", True)):
        if ckan.get(field) != expected:
            raise SystemExit(
                f"data.qld.gov.au now reports {field}={ckan.get(field)!r}, not "
                f"{expected!r}. The Queensland promotion rests on this field; "
                f"do not archive a changed licence as if nothing happened.")
    ckan_sha = archive_evidence(
        "ev_au_qld_ccby_01", QLD_CKAN_URL,
        '"license_id": "CC-BY-4.0"', ckan_text)

    svc_raw = _get(QLD_SERVICE_URL).decode("utf-8")
    svc = json.loads(svc_raw)
    svc_text = json.dumps(svc, indent=2, sort_keys=True, ensure_ascii=False)
    planet_quote = "Planet Labs Netherlands B.V."
    if planet_quote not in svc.get("copyrightText", ""):
        raise SystemExit(
            "the Queensland service no longer declares the Planet Labs clause "
            "in copyrightText. That is either good news or a metadata change; "
            "either way the mixed-rights evidence must be re-derived by hand "
            "before it is archived, not silently rewritten.")
    planet_sha = archive_evidence(
        "ev_au_qld_planet_01", QLD_SERVICE_URL,
        "© Planet Labs Netherlands B.V. reproduced under licence from "
        "Planet and Geoplex, all rights reserved", svc_text)
    return {"licence_sha256": licence_sha, "ckan_sha256": ckan_sha,
            "planet_sha256": planet_sha}


def build_uruguay() -> dict:
    blob = _get(UY_LICENCE_PDF_URL)
    pdf_sha = hashlib.sha256(blob).hexdigest()
    if pdf_sha != UY_PDF_SHA256 or len(blob) != UY_PDF_BYTES:
        raise SystemExit(
            f"the Uruguayan licence PDF changed: {len(blob)} B / {pdf_sha} "
            f"against the recorded {UY_PDF_BYTES} B / {UY_PDF_SHA256}. A "
            f"re-issued licence must be READ before it is archived.")
    text = pdf_to_text(blob)
    licence_sha = archive_licence(UY_SNAPSHOT_ID, UY_LICENCE_PDF_URL, text)
    if UY_GRANT_QUOTE not in text:
        raise SystemExit(
            "the archived Uruguayan instrument no longer contains the "
            "Autorización clause as quoted; the grant evidence must be "
            "re-derived by hand")
    write_evidence("ev_uy_ideuy_grant_01", UY_LICENCE_PDF_URL, UY_GRANT_QUOTE,
                   licence_sha, str(LICENCE_ROOT / f"{UY_SNAPSHOT_ID}.txt"))

    ckan_raw = _get(UY_CKAN_URL).decode("utf-8")
    ckan = json.loads(ckan_raw)["result"]
    ckan_text = json.dumps(ckan, indent=2, sort_keys=True, ensure_ascii=False)
    if ckan.get("license_id") != "odc-uy":
        raise SystemExit(
            f"catalogodatos.gub.uy now reports license_id="
            f"{ckan.get('license_id')!r}, not 'odc-uy'.")
    if ckan.get("license_url") != UY_LICENCE_PDF_URL:
        raise SystemExit(
            f"the CKAN record's license_url no longer points at the archived "
            f"instrument: {ckan.get('license_url')!r}")
    ckan_sha = archive_evidence(
        "ev_uy_ideuy_lda_01", UY_CKAN_URL, '"license_id": "odc-uy"', ckan_text)
    return {"licence_sha256": licence_sha, "pdf_sha256": pdf_sha,
            "ckan_sha256": ckan_sha}


def check() -> list[str]:
    """Verify what is on disk against the stores, offline."""
    from data.aerial.sources.stores import EvidenceStore, LicenceStore

    problems: list[str] = []
    lic = LicenceStore(LICENCE_ROOT)
    ev = EvidenceStore(EVIDENCE_ROOT)
    for snapshot_id in (QLD_SNAPSHOT_ID, UY_SNAPSHOT_ID):
        try:
            lic.verify(snapshot_id)
        except Exception as exc:                                   # noqa: BLE001
            problems.append(f"{snapshot_id}: {exc}")
    for evidence_id in ("ev_au_qld_ccby_grant_01", "ev_au_qld_ccby_01",
                        "ev_au_qld_planet_01", "ev_uy_ideuy_grant_01",
                        "ev_uy_ideuy_lda_01"):
        if not ev.exists(evidence_id):
            problems.append(f"{evidence_id} does not resolve")
            continue
        record = ev.load(evidence_id)
        archived = Path(record.archived_path or "")
        if not archived.exists():
            problems.append(f"{evidence_id}: archive {archived} is missing")
            continue
        text = archived.read_text(encoding="utf-8")
        if record.quote not in text:
            problems.append(
                f"{evidence_id}: quote no longer appears in its own archive")
        if _sha256_text(text) != record.sha256:
            problems.append(f"{evidence_id}: archive sha256 changed")
    return problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="verify what is on disk and fetch nothing")
    args = parser.parse_args(argv)

    if args.check:
        problems = check()
        for problem in problems:
            print(problem, file=sys.stderr)
        if problems:
            return 1
        print("southern licences verified: 2 snapshots, 5 evidence records")
        return 0

    if Path.cwd().resolve() != _REPO_ROOT:
        raise SystemExit(f"run from the repository root ({_REPO_ROOT})")
    qld = build_queensland()
    uy = build_uruguay()
    print(f"{QLD_SNAPSHOT_ID}.text_sha256: {qld['licence_sha256']}")
    print(f"  ev_au_qld_ccby_01   sha256: {qld['ckan_sha256']}")
    print(f"  ev_au_qld_planet_01 sha256: {qld['planet_sha256']}")
    print(f"{UY_SNAPSHOT_ID}.text_sha256: {uy['licence_sha256']}")
    print(f"  instrument PDF      sha256: {uy['pdf_sha256']}")
    print(f"  ev_uy_ideuy_lda_01  sha256: {uy['ckan_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
