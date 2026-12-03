"""Build the GSB1109-PERSONAL-59429 intake scenario packs.

Generates original PDF fixtures with hand-crafted XMP packets (written through
pypdf's ``PdfWriter.xmp_metadata`` bytes port) and the intake manifest that
records the fingerprints verified by the receiving side.

Packs
-----
* ``series_d``            — series D originals A/B/C; B's DerivedFrom carries
                            {DocumentID:D, InstanceID:A} plus an embedded
                            resource declaring InstanceID=C; C's DerivedFrom
                            carries only D (latest date); a supplementary A
                            arrival is byte-identical to A (same fingerprint).
* ``series_d_fp_mismatch`` — same A/B/C core plus an extra A-declaring PDF
                            with a different fingerprint -> B->A stays pending.
* ``series_e_conflict``   — series E: P<->Q mutual instance references (cycle
                            conflict) and branch R with an evidenced R->Q link.

Run from the workspace root::

    .venv/bin/python -m gallery_archive.build_packs
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from pypdf import PdfWriter
from pypdf.generic import NameObject

from .auditkit.xmp_evidence import sha256_file

HERE = Path(__file__).resolve().parent
DEFAULT_PACKS_ROOT = HERE / "packs"

RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
XMP_NS = "http://ns.adobe.com/xap/1.0/"
XMPMM_NS = "http://ns.adobe.com/xap/1.0/mm/"
STREF_NS = "http://ns.adobe.com/xap/1.0/sType/ResourceRef#"
GAL_NS = "urn:gsb:gallery:archive:59429"

_XPACK_BEGIN = '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
_XPACK_END = '<?xpacket end="w"?>'


def _esc(value: Any) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _derived_xml(refs: list[tuple[str, str | None]]) -> str:
    blocks: list[str] = []
    for document_id, instance_id in refs:
        fields = [f'          <stRef:documentID>{_esc(document_id)}</stRef:documentID>']
        if instance_id is not None:
            fields.append(
                f'          <stRef:instanceID>{_esc(instance_id)}</stRef:instanceID>'
            )
        blocks.append(
            '      <xmpMM:DerivedFrom>\n'
            '        <rdf:Description rdf:parseType="Resource">\n'
            + "\n".join(fields)
            + "\n        </rdf:Description>\n"
            '      </xmpMM:DerivedFrom>'
        )
    return "\n".join(blocks)


def _embedded_c_xml() -> str:
    """B's embedded resource: nested Description with its own xmlns:xmpMM."""
    return (
        '      <gal:EmbeddedFragment xmlns:gal="' + GAL_NS + '">\n'
        '        <rdf:Description rdf:about="urn:gsb:embedded:series-D-instance-C"\n'
        f'            xmlns:xmpMM="{XMPMM_NS}">\n'
        f'          <xmpMM:DocumentID>D</xmpMM:DocumentID>\n'
        f'          <xmpMM:InstanceID>C</xmpMM:InstanceID>\n'
        '        </rdf:Description>\n'
        '      </gal:EmbeddedFragment>'
    )


def build_xmp(
    *,
    document_id: str,
    instance_id: str,
    modify_date: str,
    create_date: str | None = None,
    metadata_date: str | None = None,
    derived_refs: list[tuple[str, str | None]] | None = None,
    embedded_c: bool = False,
    extra_body: str = "",
    creator_tool: str = "gallery-archive-builder/1.0 (pypdf)",
) -> bytes:
    create_date = create_date or modify_date
    metadata_date = metadata_date or modify_date
    derived = _derived_xml(derived_refs or [])
    embedded = _embedded_c_xml() if embedded_c else ""
    body_parts = [
        f'      <xmp:CreateDate>{_esc(create_date)}</xmp:CreateDate>',
        f'      <xmp:ModifyDate>{_esc(modify_date)}</xmp:ModifyDate>',
        f'      <xmp:MetadataDate>{_esc(metadata_date)}</xmp:MetadataDate>',
        f'      <xmp:CreatorTool>{_esc(creator_tool)}</xmp:CreatorTool>',
        f'      <xmpMM:DocumentID>{_esc(document_id)}</xmpMM:DocumentID>',
        f'      <xmpMM:InstanceID>{_esc(instance_id)}</xmpMM:InstanceID>',
    ]
    if derived:
        body_parts.append(derived)
    if embedded:
        body_parts.append(embedded)
    if extra_body:
        body_parts.append(extra_body)
    body = "\n".join(body_parts)

    xml = (
        f'{_XPACK_BEGIN}\n'
        '    <x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="gallery-archive-builder/1.0">\n'
        f'      <rdf:RDF xmlns:rdf="{RDF_NS}">\n'
        '        <rdf:Description rdf:about=""\n'
        f'            xmlns:xmp="{XMP_NS}"\n'
        f'            xmlns:xmpMM="{XMPMM_NS}"\n'
        f'            xmlns:stRef="{STREF_NS}"\n'
        f'            xmlns:gal="{GAL_NS}">\n'
        f'{body}\n'
        '        </rdf:Description>\n'
        '      </rdf:RDF>\n'
        '    </x:xmpmeta>\n'
        f'{_XPACK_END}'
    )
    return xml.encode("utf-8")


def write_pdf(path: Path, xmp_bytes: bytes, page_count: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=595.276, height=841.892)
    writer.xmp_metadata = xmp_bytes
    metadata_stream = writer.root_object["/Metadata"].get_object()
    metadata_stream[NameObject("/Type")] = NameObject("/Metadata")
    metadata_stream[NameObject("/Subtype")] = NameObject("/XML")
    with path.open("wb") as handle:
        writer.write(handle)


def _write_manifest(pack_dir: Path, case_id: str, title: str, receipts: list[dict[str, Any]]) -> None:
    for receipt in receipts:
        pdf_path = pack_dir / receipt["path"]
        receipt["intake_sha256"] = sha256_file(pdf_path)
    manifest = {
        "case_id": case_id,
        "title": title,
        "fingerprint_algorithm": "sha256-of-pdf-bytes",
        "note": "intake_sha256 is the fingerprint verified by the receiving archive at registration",
        "receipts": receipts,
    }
    (pack_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def build_series_d(root: Path) -> Path:
    pack_dir = root / "series_d"
    pdf_dir = pack_dir / "pdfs" / "series-D"
    pdf_dir.mkdir(parents=True, exist_ok=True)

    path_a = pdf_dir / "D-A.pdf"
    write_pdf(
        path_a,
        build_xmp(
            document_id="D",
            instance_id="A",
            create_date="2026-01-05T08:00:00Z",
            modify_date="2026-01-05T08:00:00Z",
        ),
    )

    path_b = pdf_dir / "D-B.pdf"
    write_pdf(
        path_b,
        build_xmp(
            document_id="D",
            instance_id="B",
            create_date="2026-02-10T08:00:00Z",
            modify_date="2026-02-11T09:30:00Z",
            derived_refs=[("D", "A")],
            embedded_c=True,
        ),
    )

    path_c = pdf_dir / "D-C.pdf"
    write_pdf(
        path_c,
        build_xmp(
            document_id="D",
            instance_id="C",
            create_date="2026-03-18T10:00:00Z",
            modify_date="2026-03-20T16:40:00Z",
            derived_refs=[("D", None)],
        ),
    )

    # Supplementary A arrival with the SAME bytes/fingerprint as the original A.
    path_a_resend = pdf_dir / "D-A-resend-same-fingerprint.pdf"
    shutil.copyfile(path_a, path_a_resend)

    receipts = [
        {
            "receipt_id": "RCV-D-001",
            "path": "pdfs/series-D/D-A.pdf",
            "role": "系列 D 原件 · 实存 A（根稿，无 DerivedFrom）",
            "received_at": "2026-01-06T09:00:00Z",
            "tags": ["series-D", "instance-A", "original"],
        },
        {
            "receipt_id": "RCV-D-002",
            "path": "pdfs/series-D/D-B.pdf",
            "role": "系列 D · 实存 B；DerivedFrom 结构化原值同时写系列 D 与实例 A；"
            "主 Description 内嵌自带命名空间的资源，其同名 InstanceID 为 C",
            "received_at": "2026-02-12T10:00:00Z",
            "tags": ["series-D", "instance-B", "derived-D-A", "embedded-instance-C-trap"],
        },
        {
            "receipt_id": "RCV-D-003",
            "path": "pdfs/series-D/D-C.pdf",
            "role": "系列 D · 实存 C；DerivedFrom 只写系列 D；最后保存日期晚于 B",
            "received_at": "2026-03-21T10:00:00Z",
            "tags": ["series-D", "instance-C", "derived-series-only", "latest-date"],
        },
        {
            "receipt_id": "RCV-D-004",
            "path": "pdfs/series-D/D-A-resend-same-fingerprint.pdf",
            "role": "随后补到的声明实例 A 的来件；与 RCV-D-001 指纹相同，是已有 A 的另一个送件",
            "received_at": "2026-04-02T14:00:00Z",
            "tags": ["series-D", "instance-A", "resend", "same-fingerprint"],
        },
    ]
    _write_manifest(
        pack_dir,
        case_id="series_d",
        title="系列 D：原件 A/B/C 与同指纹 A 补送件（主案例）",
        receipts=receipts,
    )
    return pack_dir


def build_series_d_fp_mismatch(root: Path) -> Path:
    pack_dir = root / "series_d_fp_mismatch"
    pdf_dir = pack_dir / "pdfs" / "series-D-fp"
    pdf_dir.mkdir(parents=True, exist_ok=True)

    write_pdf(
        pdf_dir / "D-A.pdf",
        build_xmp(
            document_id="D",
            instance_id="A",
            create_date="2026-01-05T08:00:00Z",
            modify_date="2026-01-05T08:00:00Z",
        ),
    )
    write_pdf(
        pdf_dir / "D-B.pdf",
        build_xmp(
            document_id="D",
            instance_id="B",
            create_date="2026-02-10T08:00:00Z",
            modify_date="2026-02-11T09:30:00Z",
            derived_refs=[("D", "A")],
            embedded_c=True,
        ),
    )
    write_pdf(
        pdf_dir / "D-C.pdf",
        build_xmp(
            document_id="D",
            instance_id="C",
            create_date="2026-03-18T10:00:00Z",
            modify_date="2026-03-20T16:40:00Z",
            derived_refs=[("D", None)],
        ),
    )
    # The supplementary A-declaring arrival is a genuinely different file
    # (two pages + later metadata + an intake note) -> different fingerprint.
    write_pdf(
        pdf_dir / "D-A-declaring-different-fingerprint.pdf",
        build_xmp(
            document_id="D",
            instance_id="A",
            create_date="2026-05-01T09:00:00Z",
            modify_date="2026-05-02T11:00:00Z",
            extra_body=(
                '      <gal:IntakeNote xmlns:gal="' + GAL_NS + '">'
                "Supplementary arrival declaring InstanceID A; distinct physical file."
                "</gal:IntakeNote>"
            ),
        ),
        page_count=2,
    )

    receipts = [
        {
            "receipt_id": "RCV-FP-001",
            "path": "pdfs/series-D-fp/D-A.pdf",
            "role": "系列 D 原件 · 已验指纹的实存 A",
            "received_at": "2026-01-06T09:00:00Z",
            "tags": ["series-D", "instance-A", "original"],
        },
        {
            "receipt_id": "RCV-FP-002",
            "path": "pdfs/series-D-fp/D-B.pdf",
            "role": "系列 D · 实存 B；DerivedFrom 指向系列 D + 实例 A（含嵌入 C 资源）",
            "received_at": "2026-02-12T10:00:00Z",
            "tags": ["series-D", "instance-B", "derived-D-A"],
        },
        {
            "receipt_id": "RCV-FP-003",
            "path": "pdfs/series-D-fp/D-C.pdf",
            "role": "系列 D · 实存 C；DerivedFrom 仅系列 D",
            "received_at": "2026-03-21T10:00:00Z",
            "tags": ["series-D", "instance-C", "series-only"],
        },
        {
            "receipt_id": "RCV-FP-004",
            "path": "pdfs/series-D-fp/D-A-declaring-different-fingerprint.pdf",
            "role": "补来的声明实例 A 的来件，但文件指纹与已有 A 不同",
            "received_at": "2026-05-03T09:00:00Z",
            "tags": ["series-D", "instance-A", "claim", "different-fingerprint"],
        },
    ]
    _write_manifest(
        pack_dir,
        case_id="series_d_fp_mismatch",
        title="系列 D 异指纹分支：A 声明冲突下 B→A 链接待核",
        receipts=receipts,
    )
    return pack_dir


def build_series_e_conflict(root: Path) -> Path:
    pack_dir = root / "series_e_conflict"
    pdf_dir = pack_dir / "pdfs" / "series-E"
    pdf_dir.mkdir(parents=True, exist_ok=True)

    write_pdf(
        pdf_dir / "E-P.pdf",
        build_xmp(
            document_id="E",
            instance_id="P",
            create_date="2026-03-28T09:00:00Z",
            modify_date="2026-04-01T09:00:00Z",
            derived_refs=[("E", "Q")],
        ),
    )
    write_pdf(
        pdf_dir / "E-Q.pdf",
        build_xmp(
            document_id="E",
            instance_id="Q",
            create_date="2026-03-30T09:00:00Z",
            modify_date="2026-04-05T09:00:00Z",
            derived_refs=[("E", "P")],
        ),
    )
    write_pdf(
        pdf_dir / "E-R.pdf",
        build_xmp(
            document_id="E",
            instance_id="R",
            create_date="2026-04-08T09:00:00Z",
            modify_date="2026-04-10T09:00:00Z",
            derived_refs=[("E", "Q")],
        ),
    )

    receipts = [
        {
            "receipt_id": "RCV-E-001",
            "path": "pdfs/series-E/E-P.pdf",
            "role": "系列 E · 实存 P；DerivedFrom 明确指向实例 Q（与 Q→P 互指）",
            "received_at": "2026-04-02T09:00:00Z",
            "tags": ["series-E", "instance-P", "mutual-ref", "conflict"],
        },
        {
            "receipt_id": "RCV-E-002",
            "path": "pdfs/series-E/E-Q.pdf",
            "role": "系列 E · 实存 Q；DerivedFrom 明确反向指向实例 P；同时是 R 的确切父稿",
            "received_at": "2026-04-06T09:00:00Z",
            "tags": ["series-E", "instance-Q", "mutual-ref", "conflict", "parent-of-R"],
        },
        {
            "receipt_id": "RCV-E-003",
            "path": "pdfs/series-E/E-R.pdf",
            "role": "系列 E 另一分支 · 实存 R；DerivedFrom 指向 Q，证据独立可核",
            "received_at": "2026-04-11T09:00:00Z",
            "tags": ["series-E", "instance-R", "clean-branch", "derived-Q"],
        },
    ]
    _write_manifest(
        pack_dir,
        case_id="series_e_conflict",
        title="系列 E：P↔Q 互指冲突，R 分支上下游单独实证",
        receipts=receipts,
    )
    return pack_dir


def build_all(root: str | Path = DEFAULT_PACKS_ROOT) -> list[Path]:
    root_path = Path(root)
    root_path.mkdir(parents=True, exist_ok=True)
    return [
        build_series_d(root_path),
        build_series_d_fp_mismatch(root_path),
        build_series_e_conflict(root_path),
    ]


def main() -> int:
    packs = build_all()
    for pack in packs:
        print(f"[build] {pack}")
    print(f"[build] {len(packs)} scenario packs written under {DEFAULT_PACKS_ROOT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
