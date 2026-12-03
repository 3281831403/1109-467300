"""gallery_archive — XMP provenance audit for the GSB1109-PERSONAL-59429 case.

The read path is pypdf's own XMP port:

* ``PdfReader(path).xmp_metadata`` gives the :class:`pypdf.xmp.XmpInformation`
  object parsed from the original PDF's ``/Metadata`` stream.
* The authoritative document/instance identity is read through the ordinary
  ``xmp_metadata.xmpmm_document_id`` / ``xmpmm_instance_id`` attribute
  properties ("普通 xmp_metadata 的属性读法照用").
* Structured ``xmpMM:DerivedFrom`` resource references and every same-named
  ``InstanceID`` declaration (including resources embedded inside the main
  ``rdf:Description``) are enumerated from the same pypdf-parsed RDF DOM so
  that each claim carries its original XMP declaration location.

Dates are recorded for reference only and are never used to infer parentage.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pypdf import PdfReader
from pypdf.generic import IndirectObject
from pypdf.xmp import RDF_NAMESPACE, XMPMM_NAMESPACE

STREF_NAMESPACE = "http://ns.adobe.com/xap/1.0/sType/ResourceRef#"
XMLNS_NAMESPACE = "http://www.w3.org/2000/xmlns/"
GALLERY_NAMESPACE = "urn:gsb:gallery:archive:59429"

PREFIX_BY_NAMESPACE: dict[str, str] = {
    "adobe:ns:meta/": "x",
    RDF_NAMESPACE: "rdf",
    "http://purl.org/dc/elements/1.1/": "dc",
    "http://ns.adobe.com/xap/1.0/": "xmp",
    "http://ns.adobe.com/pdf/1.3/": "pdf",
    XMPMM_NAMESPACE: "xmpMM",
    STREF_NAMESPACE: "stRef",
    GALLERY_NAMESPACE: "gal",
    XMLNS_NAMESPACE: "xmlns",
}

ID_NAMES = ("DocumentID", "InstanceID")


def sha256_file(path: str | Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _qname(namespace: str | None, local_name: str | None, tag_name: str | None) -> str:
    if namespace and namespace in PREFIX_BY_NAMESPACE:
        return f"{PREFIX_BY_NAMESPACE[namespace]}:{local_name or tag_name}"
    if tag_name:
        return tag_name
    return local_name or "?"


def xpath_of(element: Any) -> str:
    """Build a positional XPath for a minidom element inside the XMP packet."""
    parts: list[str] = []
    node = element
    while node is not None and node.nodeType == node.ELEMENT_NODE:
        namespace = node.namespaceURI or ""
        local = node.localName
        if not local and ":" in (node.tagName or ""):
            local = node.tagName.split(":", 1)[1]
        qname = _qname(namespace or None, local, node.tagName)
        position = 1
        parent = node.parentNode
        if parent is not None:
            for sibling in parent.childNodes:
                if sibling is node:
                    break
                if sibling.nodeType == sibling.ELEMENT_NODE:
                    sib_ns = sibling.namespaceURI or ""
                    sib_local = sibling.localName
                    if not sib_local and ":" in (sibling.tagName or ""):
                        sib_local = sibling.tagName.split(":", 1)[1]
                    if sib_ns == namespace and sib_local == local:
                        position += 1
        parts.append(f"{qname}[{position}]")
        node = parent
    return "/" + "/".join(reversed(parts))


def _tag_spans(xml_bytes: bytes, tag_name: str) -> list[tuple[int, int]]:
    """Return byte spans of every serialized element with the given qualified tag."""
    escaped = re.escape(tag_name.encode("utf-8"))
    pattern = re.compile(
        rb"<" + escaped + rb"(?=[\s>/])[^>]*?(?:/>|>.*?</" + escaped + rb">)",
        re.DOTALL,
    )
    return [(match.start(), match.end()) for match in pattern.finditer(xml_bytes)]


def _nearest_description_scope(element: Any, rdf_root: Any) -> str:
    node = element.parentNode
    while node is not None:
        if (
            node.nodeType == node.ELEMENT_NODE
            and node.namespaceURI == RDF_NAMESPACE
            and node.localName == "Description"
        ):
            if node.parentNode is rdf_root:
                about = node.getAttributeNS(RDF_NAMESPACE, "about")
                return "main-document" if about == "" else f"main-about:{about}"
            about = node.getAttributeNS(RDF_NAMESPACE, "about")
            return f"embedded-resource:{about or 'no-about'}"
        node = node.parentNode
    return "outside-description"


@dataclass
class Location:
    pdf_path: str
    metadata_object: str | None
    xpath: str | None = None
    byte_start: int | None = None
    byte_end: int | None = None
    scope: str = ""
    raw_snippet: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pdf_path": self.pdf_path,
            "metadata_object": self.metadata_object,
            "xpath": self.xpath,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
            "scope": self.scope,
            "raw_snippet": self.raw_snippet,
        }


@dataclass
class IdDeclaration:
    name: str
    value: str
    location: Location
    namespace_redeclarations: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "location": self.location.to_dict(),
            "namespace_redeclarations": self.namespace_redeclarations,
        }


@dataclass
class ResourceRef:
    raw_document_id: str | None
    raw_instance_id: str | None
    document_id_location: Location | None
    instance_id_location: Location | None
    struct_xml: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_document_id": self.raw_document_id,
            "raw_instance_id": self.raw_instance_id,
            "document_id_location": (
                self.document_id_location.to_dict() if self.document_id_location else None
            ),
            "instance_id_location": (
                self.instance_id_location.to_dict() if self.instance_id_location else None
            ),
            "struct_xml": self.struct_xml,
        }


@dataclass
class DerivedClaim:
    xpath: str
    scope: str
    location: Location
    raw_xml: str
    refs: list[ResourceRef]

    def to_dict(self) -> dict[str, Any]:
        return {
            "xpath": self.xpath,
            "scope": self.scope,
            "location": self.location.to_dict(),
            "raw_xml": self.raw_xml,
            "refs": [ref.to_dict() for ref in self.refs],
        }


@dataclass
class XmpRecord:
    pdf_path: str
    sha256: str
    page_count: int | None
    read_ok: bool
    read_error: str | None = None
    metadata_object: str | None = None
    xmp_sha256: str | None = None
    main_document_id: str | None = None
    main_instance_id: str | None = None
    create_date: str | None = None
    modify_date: str | None = None
    metadata_date: str | None = None
    id_declarations: list[IdDeclaration] = field(default_factory=list)
    derived_claims: list[DerivedClaim] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pdf_path": self.pdf_path,
            "sha256": self.sha256,
            "page_count": self.page_count,
            "read_ok": self.read_ok,
            "read_error": self.read_error,
            "metadata_object": self.metadata_object,
            "xmp_sha256": self.xmp_sha256,
            "main_document_id": self.main_document_id,
            "main_instance_id": self.main_instance_id,
            "create_date": self.create_date,
            "modify_date": self.modify_date,
            "metadata_date": self.metadata_date,
            "id_declarations": [decl.to_dict() for decl in self.id_declarations],
            "derived_claims": [claim.to_dict() for claim in self.derived_claims],
        }


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return value.isoformat()
    except AttributeError:
        return str(value)


def _xmlns_redeclarations(description: Any) -> list[dict[str, str]]:
    """Collect explicit xmlns:prefix declarations carried by an embedded resource."""
    found: list[dict[str, str]] = []
    attributes = getattr(description, "attributes", None)
    if attributes is None:
        return found
    for index in range(attributes.length):
        attr = attributes.item(index)
        if attr is None:
            continue
        name = attr.name or ""
        if attr.namespaceURI == XMLNS_NAMESPACE or name == "xmlns" or name.startswith("xmlns:"):
            prefix = name.split(":", 1)[1] if ":" in name else "(default)"
            found.append({"prefix": prefix, "namespace_uri": attr.nodeValue or ""})
    return found


def _field_text(xmp: Any, element: Any, namespace: str, local: str) -> str | None:
    for child in element.childNodes:
        if (
            child.nodeType == child.ELEMENT_NODE
            and child.namespaceURI == namespace
            and child.localName == local
        ):
            text = xmp._get_text(child).strip()
            return text or None
    attr = element.getAttributeNodeNS(namespace, local)
    if attr is not None and attr.nodeValue:
        return attr.nodeValue.strip()
    descendants = element.getElementsByTagNameNS(namespace, local)
    if descendants.length:
        text = xmp._get_text(descendants.item(0)).strip()
        return text or None
    return None


def read_xmp_record(pdf_path: str | Path) -> XmpRecord:
    """Read one original PDF through pypdf and extract its XMP provenance evidence."""
    path = Path(pdf_path)
    digest = sha256_file(path)
    record = XmpRecord(
        pdf_path=str(path),
        sha256=digest,
        page_count=None,
        read_ok=False,
    )
    try:
        reader = PdfReader(str(path))
        record.page_count = len(reader.pages)
        xmp = reader.xmp_metadata
        if xmp is None:
            record.read_error = "PDF has no document-level /Metadata XMP stream"
            return record

        root = reader.trailer["/Root"]
        metadata_value = root.get("/Metadata")
        if isinstance(metadata_value, IndirectObject):
            record.metadata_object = (
                f"PDF object {metadata_value.idnum} {metadata_value.generation} R "
                "(/Root/Metadata)"
            )
        elif metadata_value is not None:
            record.metadata_object = "/Root/Metadata (direct object)"

        raw_xmp = xmp.stream.get_data()
        if isinstance(raw_xmp, str):
            raw_xmp = raw_xmp.encode("utf-8")
        record.xmp_sha256 = hashlib.sha256(raw_xmp).hexdigest()

        # --- Authoritative identity via the ordinary xmp_metadata properties ---
        record.main_document_id = xmp.xmpmm_document_id
        record.main_instance_id = xmp.xmpmm_instance_id
        record.create_date = _iso(xmp.xmp_create_date)
        record.modify_date = _iso(xmp.xmp_modify_date)
        record.metadata_date = _iso(xmp.xmp_metadata_date)

        rdf_root = xmp.rdf_root

        # --- Every same-named DocumentID / InstanceID declaration, with locators ---
        spans_by_tag: dict[str, list[tuple[int, int]]] = {}
        span_cursor: dict[str, int] = {}

        def span_for(tag_name: str) -> tuple[int | None, int | None]:
            if tag_name not in spans_by_tag:
                spans_by_tag[tag_name] = _tag_spans(raw_xmp, tag_name)
            index = span_cursor.get(tag_name, 0)
            span_cursor[tag_name] = index + 1
            spans = spans_by_tag[tag_name]
            if index < len(spans):
                return spans[index]
            return None, None

        for name in ID_NAMES:
            elements = rdf_root.getElementsByTagNameNS(XMPMM_NAMESPACE, name)
            for element in elements:
                value = xmp._get_text(element).strip()
                if not value and element.nodeType == element.ATTRIBUTE_NODE:
                    value = element.nodeValue or ""
                start, end = span_for(element.tagName)
                scope = _nearest_description_scope(element, rdf_root)
                snippet = None
                if start is not None and end is not None:
                    snippet = raw_xmp[start:end].decode("utf-8", errors="replace")[:500]
                redecls: list[dict[str, str]] = []
                if "embedded-resource" in scope:
                    ancestor = element.parentNode
                    while ancestor is not None:
                        if (
                            ancestor.nodeType == ancestor.ELEMENT_NODE
                            and ancestor.namespaceURI == RDF_NAMESPACE
                            and ancestor.localName == "Description"
                        ):
                            redecls = _xmlns_redeclarations(ancestor)
                            break
                        ancestor = ancestor.parentNode
                location = Location(
                    pdf_path=str(path),
                    metadata_object=record.metadata_object,
                    xpath=xpath_of(element),
                    byte_start=start,
                    byte_end=end,
                    scope=scope,
                    raw_snippet=snippet,
                )
                record.id_declarations.append(
                    IdDeclaration(
                        name=name,
                        value=value,
                        location=location,
                        namespace_redeclarations=redecls,
                    )
                )

        # --- Structured xmpMM:DerivedFrom resource references ---
        derived_elements = rdf_root.getElementsByTagNameNS(XMPMM_NAMESPACE, "DerivedFrom")
        for derived in derived_elements:
            start, end = span_for(derived.tagName)
            scope = _nearest_description_scope(derived, rdf_root)
            raw_xml = derived.toxml()
            location = Location(
                pdf_path=str(path),
                metadata_object=record.metadata_object,
                xpath=xpath_of(derived),
                byte_start=start,
                byte_end=end,
                scope=scope,
                raw_snippet=raw_xml[:800],
            )

            resource_descriptions: list[Any] = []
            for child in derived.childNodes:
                if (
                    child.nodeType == child.ELEMENT_NODE
                    and child.namespaceURI == RDF_NAMESPACE
                    and child.localName == "Description"
                ):
                    resource_descriptions.append(child)
            if not resource_descriptions:
                resource_descriptions = list(
                    derived.getElementsByTagNameNS(RDF_NAMESPACE, "Description")
                )
            if not resource_descriptions and (
                derived.getElementsByTagNameNS(STREF_NAMESPACE, "documentID").length
                or derived.getElementsByTagNameNS(STREF_NAMESPACE, "instanceID").length
            ):
                resource_descriptions = [derived]

            refs: list[ResourceRef] = []
            for desc in resource_descriptions:
                doc_value = _field_text(xmp, desc, STREF_NAMESPACE, "documentID")
                inst_value = _field_text(xmp, desc, STREF_NAMESPACE, "instanceID")

                def field_location(local: str, value: str | None) -> Location | None:
                    field_element = None
                    for child in desc.childNodes:
                        if (
                            child.nodeType == child.ELEMENT_NODE
                            and child.namespaceURI == STREF_NAMESPACE
                            and child.localName == local
                        ):
                            field_element = child
                            break
                    if field_element is None:
                        return None
                    f_start, f_end = span_for(field_element.tagName)
                    return Location(
                        pdf_path=str(path),
                        metadata_object=record.metadata_object,
                        xpath=xpath_of(field_element),
                        byte_start=f_start,
                        byte_end=f_end,
                        scope=scope,
                        raw_snippet=(
                            raw_xmp[f_start:f_end].decode("utf-8", errors="replace")[:300]
                            if f_start is not None and f_end is not None
                            else None
                        ),
                    )

                refs.append(
                    ResourceRef(
                        raw_document_id=doc_value,
                        raw_instance_id=inst_value,
                        document_id_location=field_location("documentID", doc_value),
                        instance_id_location=field_location("instanceID", inst_value),
                        struct_xml=desc.toxml()[:1200],
                    )
                )

            record.derived_claims.append(
                DerivedClaim(
                    xpath=xpath_of(derived),
                    scope=scope,
                    location=location,
                    raw_xml=raw_xml[:2000],
                    refs=refs,
                )
            )

        record.read_ok = True
        return record
    except Exception as exc:  # noqa: BLE001 - the audit must record bad files, not crash
        record.read_error = f"{type(exc).__name__}: {exc}"
        return record
