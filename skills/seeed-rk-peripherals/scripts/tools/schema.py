#!/usr/bin/env python3
"""Pure-stdlib closed-world XSD 1.0 & JSON Schema 2020-12 subset validator.

Implements AD-17 and AD-23:
- Zero third-party imports (runs cleanly under `python3 -I -S`).
- Enforces the exact XSD 1.0 and JSON Schema 2020-12 supported subsets from contract.yaml.
- Exports `load_xsd_enums()` directly from `common.xsd` so Python code never duplicates enums.
- Enforces closed-world attribute/element checking, pin contiguity, sibling ID/branch uniqueness,
  and strict cross-file ID references (`expander_ref` in `exp_ids` only, `owner_target_ref`,
  `pipeline_ref_item/@ref`, `controller_item/@ref`, `i2c_controller_ref`, `clock_ref`, etc.).
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

XS_NS = "http://www.w3.org/2001/XMLSchema"

ALLOWED_XSD_ELEMENTS: frozenset[str] = frozenset(
    {
        "schema",
        "include",
        "element",
        "complexType",
        "simpleType",
        "sequence",
        "choice",
        "attribute",
        "restriction",
        "enumeration",
        "pattern",
        "minLength",
        "maxLength",
        "minInclusive",
        "maxInclusive",
        "whiteSpace",
    }
)

ALLOWED_XSD_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "name",
        "type",
        "ref",
        "use",
        "default",
        "minOccurs",
        "maxOccurs",
        "base",
        "value",
        "schemaLocation",
        "targetNamespace",
        "elementFormDefault",
    }
)

FORBIDDEN_XSD_ELEMENTS: frozenset[str] = frozenset(
    {
        "any",
        "anyAttribute",
        "substitutionGroup",
        "redefine",
        "key",
        "keyref",
        "unique",
        "all",
        "list",
        "simpleContent",
        "extension",
        "annotation",
    }
)

ALLOWED_JSON_KEYWORDS: frozenset[str] = frozenset(
    {
        "$schema",
        "$id",
        "$defs",
        "$ref",
        "title",
        "type",
        "properties",
        "required",
        "additionalProperties",
        "enum",
        "const",
        "pattern",
        "minLength",
        "minItems",
        "items",
        "allOf",
        "if",
        "then",
        "not",
    }
)

FORBIDDEN_JSON_KEYWORDS: frozenset[str] = frozenset(
    {
        "patternProperties",
        "unevaluatedProperties",
        "anyOf",
        "oneOf",
        "description",
    }
)

BUILTIN_SIMPLE_TYPES: frozenset[str] = frozenset({"string", "integer", "positiveInteger", "boolean"})


class SchemaSubsetError(ValueError):
    """Raised when an XSD or JSON Schema uses an unsupported or forbidden keyword."""


def _strip_ns(tag: str) -> Tuple[Optional[str], str]:
    if tag.startswith("{"):
        ns, local = tag[1:].split("}", 1)
        return ns, local
    return None, tag


def _strip_prefix(name: str) -> str:
    if ":" in name:
        return name.split(":", 1)[1]
    return name


def _parse_occurs(val: Optional[str], default: int) -> Optional[int]:
    if val is None:
        return default
    if val == "unbounded":
        return None
    return int(val)


@dataclass
class SimpleTypeDef:
    name: str
    base: str
    enumerations: Tuple[str, ...] = ()
    patterns: Tuple[str, ...] = ()
    min_length: Optional[int] = None
    max_length: Optional[int] = None
    min_inclusive: Optional[int] = None
    max_inclusive: Optional[int] = None
    whitespace: Optional[str] = None


@dataclass
class AttrSpec:
    name: str
    type_name: str
    use: str = "optional"
    default: Optional[str] = None


@dataclass
class ElementSpec:
    name: str
    type_name: Optional[str] = None
    complex_type: Optional["ComplexTypeDef"] = None
    min_occurs: int = 1
    max_occurs: Optional[int] = 1  # None == unbounded


@dataclass
class ParticleGroup:
    kind: str  # "sequence" or "choice"
    items: List[Any] = field(default_factory=list)  # ElementSpec | ParticleGroup
    min_occurs: int = 1
    max_occurs: Optional[int] = 1


@dataclass
class ComplexTypeDef:
    name: Optional[str]
    particle: Optional[ParticleGroup] = None
    attributes: Dict[str, AttrSpec] = field(default_factory=dict)


class XsdValidator:
    """Closed-world XSD 1.0 subset validator."""

    def __init__(
        self,
        simple_types: Dict[str, SimpleTypeDef],
        complex_types: Dict[str, ComplexTypeDef],
        global_elements: Dict[str, ElementSpec],
    ) -> None:
        self.simple_types = simple_types
        self.complex_types = complex_types
        self.global_elements = global_elements

    def validate_xml_file(self, xml_path: Path | str) -> List[str]:
        p = Path(xml_path)
        try:
            raw = p.read_bytes()
        except OSError as exc:
            return [f"{p}: failed to read XML file: {exc}"]
        return self.validate_xml_bytes(raw, source_name=str(p))

    def validate_xml_bytes(self, xml_bytes: bytes, source_name: str = "<bytes>") -> List[str]:
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError as exc:
            return [f"{source_name}: XML parse error: {exc}"]
        return self.validate_element_tree(root, source_name=source_name)

    def validate_element_tree(self, root: ET.Element, source_name: str = "<xml>") -> List[str]:
        errors: List[str] = []
        ns, local = _strip_ns(root.tag)
        if ns is not None:
            errors.append(f"{source_name}: unexpected XML namespace '{ns}' on <{local}>")
            return errors
        if local not in self.global_elements:
            errors.append(
                f"{source_name}: undeclared root element <{local}> (expected one of {sorted(self.global_elements)})"
            )
            return errors
        spec = self.global_elements[local]
        self._validate_element(root, spec, f"{source_name}:/{local}", errors)
        return errors

    def _resolve_type(self, spec: ElementSpec) -> Tuple[Optional[SimpleTypeDef], Optional[ComplexTypeDef], Optional[str]]:
        if spec.complex_type is not None:
            return None, spec.complex_type, None
        tname = _strip_prefix(spec.type_name or "string")
        if tname in self.complex_types:
            return None, self.complex_types[tname], None
        if tname in self.simple_types:
            return self.simple_types[tname], None, None
        if tname in BUILTIN_SIMPLE_TYPES:
            return None, None, tname
        return None, None, None

    def _validate_simple_value(self, value: str, type_name: str, ctx: str, errors: List[str]) -> None:
        tname = _strip_prefix(type_name)
        if tname in self.simple_types:
            st = self.simple_types[tname]
            v = value.strip() if st.whitespace == "collapse" else value
            if st.base and st.base != "string":
                self._validate_simple_value(v, st.base, ctx, errors)
            if st.enumerations and v not in st.enumerations:
                errors.append(
                    f"{ctx}: invalid value '{v}' for enum {st.name} (allowed: {', '.join(st.enumerations)})"
                )
            for pat in st.patterns:
                if re.fullmatch(pat, v) is None:
                    errors.append(f"{ctx}: value '{v}' does not match pattern '{pat}' for {st.name}")
            if st.min_length is not None and len(v) < st.min_length:
                errors.append(f"{ctx}: value '{v}' length {len(v)} < minLength {st.min_length} for {st.name}")
            if st.max_length is not None and len(v) > st.max_length:
                errors.append(f"{ctx}: value '{v}' length {len(v)} > maxLength {st.max_length} for {st.name}")
            if st.min_inclusive is not None or st.max_inclusive is not None:
                try:
                    num = int(v)
                except ValueError:
                    errors.append(f"{ctx}: value '{v}' is not a valid integer for {st.name}")
                    return
                if st.min_inclusive is not None and num < st.min_inclusive:
                    errors.append(f"{ctx}: value {num} < minInclusive {st.min_inclusive} for {st.name}")
                if st.max_inclusive is not None and num > st.max_inclusive:
                    errors.append(f"{ctx}: value {num} > maxInclusive {st.max_inclusive} for {st.name}")
            return

        if tname == "string":
            return
        if tname == "integer":
            try:
                int(value.strip())
            except ValueError:
                errors.append(f"{ctx}: invalid xs:integer '{value}'")
            return
        if tname == "positiveInteger":
            try:
                num = int(value.strip())
                if num < 1:
                    errors.append(f"{ctx}: xs:positiveInteger must be >= 1, got {num}")
            except ValueError:
                errors.append(f"{ctx}: invalid xs:positiveInteger '{value}'")
            return
        if tname == "boolean":
            if value.strip() not in ("true", "false", "1", "0"):
                errors.append(f"{ctx}: invalid xs:boolean '{value}' (expected true/false/1/0)")
            return
        errors.append(f"{ctx}: unknown type '{type_name}'")

    def _validate_element(self, elem: ET.Element, spec: ElementSpec, ctx: str, errors: List[str]) -> None:
        st, ct, builtin = self._resolve_type(spec)
        if st is None and ct is None and builtin is None:
            errors.append(f"{ctx}: unresolved XSD type '{spec.type_name}'")
            return

        if st is not None or builtin is not None:
            # Simple type element: must have zero attributes and zero child elements
            if elem.attrib:
                for ak in sorted(elem.attrib):
                    errors.append(f"{ctx}: undeclared attribute '{ak}' on simple-type element <{spec.name}>")
            if list(elem):
                errors.append(f"{ctx}: simple-type element <{spec.name}> cannot contain child elements")
            text = elem.text or ""
            tname = st.name if st is not None else (builtin or "string")
            self._validate_simple_value(text, tname, f"{ctx}/text()", errors)
            return

        assert ct is not None
        # Closed-world attribute checking
        for ak, av in elem.attrib.items():
            ans, alocal = _strip_ns(ak)
            if ans is not None:
                errors.append(f"{ctx}: unexpected namespaced attribute '{ak}'")
                continue
            if alocal not in ct.attributes:
                errors.append(f"{ctx}: undeclared attribute '@{alocal}' on <{spec.name}>")
                continue
            aspec = ct.attributes[alocal]
            self._validate_simple_value(av, aspec.type_name, f"{ctx}/@{alocal}", errors)

        for aname, aspec in ct.attributes.items():
            if aspec.use == "required" and aname not in elem.attrib:
                errors.append(f"{ctx}: missing required attribute '@{aname}' on <{spec.name}>")

        # Reject non-whitespace text in element-only complexType
        if elem.text and elem.text.strip():
            errors.append(f"{ctx}: unexpected text content '{elem.text.strip()}' in complexType <{spec.name}>")
        for child in elem:
            if child.tail and child.tail.strip():
                errors.append(f"{ctx}: unexpected mixed text '{child.tail.strip()}' inside <{spec.name}>")

        children = list(elem)
        for ch in children:
            cns, clocal = _strip_ns(ch.tag)
            if cns is not None:
                errors.append(f"{ctx}: unexpected namespace '{cns}' on child <{clocal}>")

        if ct.particle is None:
            if children:
                bad = ", ".join(f"<{_strip_ns(c.tag)[1]}>" for c in children)
                errors.append(f"{ctx}: unexpected child element(s) {bad} inside empty complexType <{spec.name}>")
            return

        consumed, match_errors = self._match_particle(children, 0, ct.particle, ctx)
        if match_errors:
            errors.extend(match_errors)
        elif consumed < len(children):
            extra = children[consumed]
            _, elocal = _strip_ns(extra.tag)
            errors.append(f"{ctx}: unexpected/undeclared child element <{elocal}> inside <{spec.name}>")
        else:
            # Validate each matched child element recursively
            self._validate_matched_children(children, ct.particle, ctx, errors)

        # Sibling uniqueness checks: unique `id` and unique `<branch name="...">`
        self._check_sibling_uniqueness(children, ctx, errors)
        # Contiguous pin numbering on <pins> when present
        if spec.name == "connector":
            self._check_connector_pins(elem, ctx, errors)
        if spec.name == "trace_chain":
            self._check_trace_chain_hops(elem, ctx, errors)

    def _match_particle(
        self,
        children: List[ET.Element],
        idx: int,
        particle: Any,
        ctx: str,
    ) -> Tuple[int, List[str]]:
        if isinstance(particle, ElementSpec):
            count = 0
            pos = idx
            while pos < len(children) and (particle.max_occurs is None or count < particle.max_occurs):
                _, cname = _strip_ns(children[pos].tag)
                if cname != particle.name:
                    break
                count += 1
                pos += 1
            if count < particle.min_occurs:
                found = _strip_ns(children[pos].tag)[1] if pos < len(children) else "<EOF>"
                return idx, [
                    f"{ctx}: expected at least {particle.min_occurs} <{particle.name}> (found {count}, next={found})"
                ]
            return pos, []

        assert isinstance(particle, ParticleGroup)
        if particle.kind == "sequence":
            occ = 0
            pos = idx
            while particle.max_occurs is None or occ < particle.max_occurs:
                snap = pos
                cur = pos
                ok = True
                seq_errs: List[str] = []
                for sub in particle.items:
                    nxt, errs = self._match_particle(children, cur, sub, ctx)
                    if errs:
                        ok = False
                        seq_errs = errs
                        break
                    cur = nxt
                if not ok:
                    if occ < particle.min_occurs:
                        return idx, seq_errs
                    pos = snap
                    break
                if cur == snap:
                    # Matched zero elements (all items optional) -> avoid infinite loop
                    if occ < particle.min_occurs:
                        occ += 1
                    break
                pos = cur
                occ += 1
            if occ < particle.min_occurs:
                return idx, [f"{ctx}: sequence failed minOccurs={particle.min_occurs}"]
            return pos, []

        if particle.kind == "choice":
            occ = 0
            pos = idx
            while particle.max_occurs is None or occ < particle.max_occurs:
                matched_any = False
                for sub in particle.items:
                    nxt, errs = self._match_particle(children, pos, sub, ctx)
                    if not errs and nxt > pos:
                        pos = nxt
                        matched_any = True
                        break
                if not matched_any:
                    break
                occ += 1
            if occ < particle.min_occurs:
                found = _strip_ns(children[pos].tag)[1] if pos < len(children) else "<EOF>"
                allowed = [it.name for it in particle.items if isinstance(it, ElementSpec)]
                return idx, [f"{ctx}: choice expected one of {allowed}, found {found}"]
            return pos, []

        return idx, [f"{ctx}: unsupported particle kind '{particle.kind}'"]

    def _validate_matched_children(
        self,
        children: List[ET.Element],
        particle: ParticleGroup,
        ctx: str,
        errors: List[str],
    ) -> None:
        # Build name -> ElementSpec map from particle tree (all distinct element names in same container)
        spec_map: Dict[str, List[ElementSpec]] = {}

        def _collect(p: Any) -> None:
            if isinstance(p, ElementSpec):
                spec_map.setdefault(p.name, []).append(p)
            elif isinstance(p, ParticleGroup):
                for sub in p.items:
                    _collect(sub)

        _collect(particle)
        seen_idx: Dict[str, int] = {}
        for ch in children:
            _, cname = _strip_ns(ch.tag)
            specs = spec_map.get(cname)
            if not specs:
                errors.append(f"{ctx}: undeclared child element <{cname}>")
                continue
            occ = seen_idx.get(cname, 0)
            seen_idx[cname] = occ + 1
            self._validate_element(ch, specs[0], f"{ctx}/{cname}[{occ}]", errors)

    @staticmethod
    def _check_sibling_uniqueness(children: List[ET.Element], ctx: str, errors: List[str]) -> None:
        seen_ids: Set[str] = set()
        seen_branches: Set[str] = set()
        for ch in children:
            _, cname = _strip_ns(ch.tag)
            cid = ch.attrib.get("id")
            if cid is not None:
                if cid in seen_ids:
                    errors.append(f"{ctx}: duplicate sibling id '{cid}' on <{cname}>")
                seen_ids.add(cid)
            if cname == "branch":
                bname = ch.attrib.get("name")
                if bname is not None:
                    if bname in seen_branches:
                        errors.append(f"{ctx}: duplicate <branch name=\"{bname}\"> entry")
                    seen_branches.add(bname)

    @staticmethod
    def _check_connector_pins(conn_elem: ET.Element, ctx: str, errors: List[str]) -> None:
        pins_el = conn_elem.find("pins")
        if pins_el is None:
            return
        numbers: List[int] = []
        for p in pins_el.findall("pin"):
            raw = p.attrib.get("number")
            if raw is None:
                continue
            try:
                numbers.append(int(raw))
            except ValueError:
                continue
        if not numbers:
            return
        if len(numbers) != len(set(numbers)):
            errors.append(f"{ctx}/pins: duplicate pin numbers in {sorted(numbers)}")
            return
        expected_count_raw = conn_elem.attrib.get("pin_count")
        expected_max = int(expected_count_raw) if expected_count_raw else max(numbers)
        expected_seq = list(range(1, expected_max + 1))
        if sorted(numbers) != expected_seq:
            errors.append(
                f"{ctx}/pins: non-contiguous pin numbering (got {sorted(numbers)}, expected 1..{expected_max})"
            )

    @staticmethod
    def _check_trace_chain_hops(tc_elem: ET.Element, ctx: str, errors: List[str]) -> None:
        orders: List[int] = []
        for hop in tc_elem.findall("hop"):
            raw = hop.attrib.get("order")
            if raw is None:
                continue
            try:
                orders.append(int(raw))
            except ValueError:
                continue
        if not orders:
            return
        if len(orders) != len(set(orders)):
            errors.append(f"{ctx}: duplicate trace_chain hop order in {sorted(orders)}")
            return
        expected = list(range(1, len(orders) + 1))
        if sorted(orders) != expected:
            errors.append(
                f"{ctx}: non-contiguous trace_chain hop ordering (got {sorted(orders)}, expected 1..{len(orders)})"
            )


def _check_xsd_node_subset(elem: ET.Element, xsd_path: Path) -> None:
    ns, local = _strip_ns(elem.tag)
    if ns != XS_NS:
        raise SchemaSubsetError(
            f"{xsd_path}: XSD element <{local}> has disallowed namespace '{ns}' (expected '{XS_NS}')"
        )
    if local in FORBIDDEN_XSD_ELEMENTS:
        raise SchemaSubsetError(f"{xsd_path}: forbidden XSD construct 'xs:{local}'")
    if local not in ALLOWED_XSD_ELEMENTS:
        raise SchemaSubsetError(f"{xsd_path}: unsupported XSD element 'xs:{local}'")
    for ak in elem.attrib:
        ans, alocal = _strip_ns(ak)
        if ans is not None:
            raise SchemaSubsetError(f"{xsd_path}: unsupported namespaced XSD attribute '{ak}' on <xs:{local}>")
        if alocal not in ALLOWED_XSD_ATTRIBUTES:
            raise SchemaSubsetError(f"{xsd_path}: unsupported XSD attribute '{alocal}' on <xs:{local}>")
    for ch in elem:
        _check_xsd_node_subset(ch, xsd_path)


def _parse_simple_type(elem: ET.Element, xsd_path: Path) -> SimpleTypeDef:
    name = elem.attrib.get("name", "")
    restr = elem.find(f"{{{XS_NS}}}restriction")
    if restr is None:
        raise SchemaSubsetError(f"{xsd_path}: <xs:simpleType name='{name}'> must contain <xs:restriction>")
    base = _strip_prefix(restr.attrib.get("base", "string"))
    enums: List[str] = []
    patterns: List[str] = []
    min_len: Optional[int] = None
    max_len: Optional[int] = None
    min_inc: Optional[int] = None
    max_inc: Optional[int] = None
    ws: Optional[str] = None
    for ch in restr:
        _, local = _strip_ns(ch.tag)
        val = ch.attrib.get("value", "")
        if local == "enumeration":
            enums.append(val)
        elif local == "pattern":
            patterns.append(val)
        elif local == "minLength":
            min_len = int(val)
        elif local == "maxLength":
            max_len = int(val)
        elif local == "minInclusive":
            min_inc = int(val)
        elif local == "maxInclusive":
            max_inc = int(val)
        elif local == "whiteSpace":
            ws = val
        else:
            raise SchemaSubsetError(f"{xsd_path}: unsupported restriction facet 'xs:{local}'")
    return SimpleTypeDef(
        name=name,
        base=base,
        enumerations=tuple(enums),
        patterns=tuple(patterns),
        min_length=min_len,
        max_length=max_len,
        min_inclusive=min_inc,
        max_inclusive=max_inc,
        whitespace=ws,
    )


def _parse_particle(elem: ET.Element, xsd_path: Path) -> ParticleGroup:
    _, local = _strip_ns(elem.tag)
    group = ParticleGroup(
        kind=local,
        min_occurs=_parse_occurs(elem.attrib.get("minOccurs"), 1) or 0,
        max_occurs=_parse_occurs(elem.attrib.get("maxOccurs"), 1),
    )
    for ch in elem:
        _, clocal = _strip_ns(ch.tag)
        if clocal == "element":
            group.items.append(_parse_element_decl(ch, xsd_path))
        elif clocal in ("sequence", "choice"):
            group.items.append(_parse_particle(ch, xsd_path))
        else:
            raise SchemaSubsetError(f"{xsd_path}: unexpected element 'xs:{clocal}' inside xs:{local}")
    return group


def _parse_complex_type(elem: ET.Element, xsd_path: Path) -> ComplexTypeDef:
    name = elem.attrib.get("name")
    particle: Optional[ParticleGroup] = None
    attrs: Dict[str, AttrSpec] = {}
    for ch in elem:
        _, local = _strip_ns(ch.tag)
        if local in ("sequence", "choice"):
            if particle is not None:
                raise SchemaSubsetError(f"{xsd_path}: multiple particle groups inside complexType '{name}'")
            particle = _parse_particle(ch, xsd_path)
        elif local == "attribute":
            aname = ch.attrib.get("name")
            atype = ch.attrib.get("type", "xs:string")
            ause = ch.attrib.get("use", "optional")
            adefault = ch.attrib.get("default")
            if not aname:
                raise SchemaSubsetError(f"{xsd_path}: <xs:attribute> missing 'name'")
            attrs[aname] = AttrSpec(name=aname, type_name=atype, use=ause, default=adefault)
        else:
            raise SchemaSubsetError(f"{xsd_path}: unsupported child 'xs:{local}' inside complexType")
    return ComplexTypeDef(name=name, particle=particle, attributes=attrs)


def _parse_element_decl(elem: ET.Element, xsd_path: Path) -> ElementSpec:
    name = elem.attrib.get("name")
    if not name:
        raise SchemaSubsetError(f"{xsd_path}: <xs:element> missing 'name'")
    type_name = elem.attrib.get("type")
    min_occ = _parse_occurs(elem.attrib.get("minOccurs"), 1)
    max_occ = _parse_occurs(elem.attrib.get("maxOccurs"), 1)
    inline_ct: Optional[ComplexTypeDef] = None
    for ch in elem:
        _, local = _strip_ns(ch.tag)
        if local == "complexType":
            inline_ct = _parse_complex_type(ch, xsd_path)
        else:
            raise SchemaSubsetError(f"{xsd_path}: unsupported child 'xs:{local}' in <xs:element name='{name}'>")
    return ElementSpec(
        name=name,
        type_name=type_name,
        complex_type=inline_ct,
        min_occurs=min_occ if min_occ is not None else 1,
        max_occurs=max_occ,
    )


def compile_xsd(xsd_path: Path | str) -> XsdValidator:
    """Compile an XSD 1.0 schema (and its includes) under strict subset checks."""
    simple_types: Dict[str, SimpleTypeDef] = {}
    complex_types: Dict[str, ComplexTypeDef] = {}
    global_elements: Dict[str, ElementSpec] = {}
    visited: Set[Path] = set()

    def _load(p: Path) -> None:
        rp = p.resolve()
        if rp in visited:
            return
        visited.add(rp)
        tree = ET.parse(rp)
        root = tree.getroot()
        _check_xsd_node_subset(root, rp)
        _, rlocal = _strip_ns(root.tag)
        if rlocal != "schema":
            raise SchemaSubsetError(f"{rp}: XSD root element must be <xs:schema>, got <{rlocal}>")
        for ch in root:
            _, local = _strip_ns(ch.tag)
            if local == "include":
                loc = ch.attrib.get("schemaLocation")
                if not loc:
                    raise SchemaSubsetError(f"{rp}: <xs:include> missing schemaLocation")
                _load(rp.parent / loc)
            elif local == "simpleType":
                st = _parse_simple_type(ch, rp)
                if not st.name:
                    raise SchemaSubsetError(f"{rp}: top-level <xs:simpleType> missing name")
                simple_types[st.name] = st
            elif local == "complexType":
                ct = _parse_complex_type(ch, rp)
                if not ct.name:
                    raise SchemaSubsetError(f"{rp}: top-level <xs:complexType> missing name")
                complex_types[ct.name] = ct
            elif local == "element":
                el = _parse_element_decl(ch, rp)
                global_elements[el.name] = el
            else:
                raise SchemaSubsetError(f"{rp}: unsupported top-level XSD element 'xs:{local}'")

    _load(Path(xsd_path))
    return XsdValidator(simple_types=simple_types, complex_types=complex_types, global_elements=global_elements)


def load_xsd_enums(schemas_dir: Path | str | None = None) -> Dict[str, Tuple[str, ...]]:
    """Export all closed enum simpleTypes directly from common.xsd (zero duplicate Python tables)."""
    if schemas_dir is None:
        schemas_dir = Path(__file__).resolve().parents[2] / "assets" / "schemas"
    common_path = Path(schemas_dir) / "common.xsd"
    validator = compile_xsd(common_path)
    return {
        name: st.enumerations
        for name, st in validator.simple_types.items()
        if st.enumerations
    }


class JsonSchemaValidator:
    """Closed-world JSON Schema Draft 2020-12 subset validator."""

    def __init__(self, schema: Dict[str, Any], source_name: str = "<json-schema>") -> None:
        self.schema = schema
        self.source_name = source_name
        self.defs: Dict[str, Any] = schema.get("$defs", {})

    def validate_file(self, json_path: Path | str) -> List[str]:
        p = Path(json_path)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return [f"{p}: failed to parse JSON: {exc}"]
        return self.validate(data, source_name=str(p))

    def validate(self, data: Any, source_name: str = "<json>") -> List[str]:
        errors: List[str] = []
        self._validate_node(data, self.schema, source_name, errors)
        return errors

    def _resolve_ref(self, ref: str, ctx: str, errors: List[str]) -> Optional[Dict[str, Any]]:
        if not ref.startswith("#/$defs/"):
            errors.append(f"{ctx}: unsupported $ref '{ref}' (only #/$defs/<name> supported)")
            return None
        key = ref[len("#/$defs/") :]
        if key not in self.defs or not isinstance(self.defs[key], dict):
            errors.append(f"{ctx}: dangling $ref '{ref}'")
            return None
        return self.defs[key]

    @staticmethod
    def _matches_type(val: Any, expected: str) -> bool:
        if expected == "object":
            return isinstance(val, dict)
        if expected == "array":
            return isinstance(val, list)
        if expected == "string":
            return isinstance(val, str)
        if expected == "integer":
            return isinstance(val, int) and not isinstance(val, bool)
        if expected == "number":
            return isinstance(val, (int, float)) and not isinstance(val, bool)
        if expected == "boolean":
            return isinstance(val, bool)
        if expected == "null":
            return val is None
        return False

    def _validate_node(self, val: Any, node: Dict[str, Any], ctx: str, errors: List[str]) -> None:
        if "$ref" in node:
            target = self._resolve_ref(node["$ref"], ctx, errors)
            if target is None:
                return
            self._validate_node(val, target, ctx, errors)

        if "const" in node:
            if val != node["const"]:
                errors.append(f"{ctx}: expected const {node['const']!r}, got {val!r}")

        if "enum" in node:
            if val not in node["enum"]:
                errors.append(f"{ctx}: value {val!r} not in enum {node['enum']}")

        if "type" in node:
            tval = node["type"]
            allowed_types = [tval] if isinstance(tval, str) else list(tval)
            if not any(self._matches_type(val, t) for t in allowed_types):
                errors.append(f"{ctx}: expected type {tval}, got {type(val).__name__}")
                return

        if isinstance(val, str):
            if "minLength" in node and len(val) < node["minLength"]:
                errors.append(f"{ctx}: string length {len(val)} < minLength {node['minLength']}")
            if "pattern" in node and re.search(node["pattern"], val) is None:
                errors.append(f"{ctx}: string '{val}' does not match pattern '{node['pattern']}'")

        if isinstance(val, list):
            if "minItems" in node and len(val) < node["minItems"]:
                errors.append(f"{ctx}: array length {len(val)} < minItems {node['minItems']}")
            if "items" in node and isinstance(node["items"], dict):
                for i, item in enumerate(val):
                    self._validate_node(item, node["items"], f"{ctx}[{i}]", errors)

        if isinstance(val, dict):
            for req in node.get("required", []):
                if req not in val:
                    errors.append(f"{ctx}: missing required key '{req}'")
            props = node.get("properties", {})
            addl = node.get("additionalProperties", True)
            for k, v in val.items():
                if k in props:
                    self._validate_node(v, props[k], f"{ctx}.{k}", errors)
                elif addl is False:
                    errors.append(f"{ctx}: undeclared property '{k}' (additionalProperties=false)")
                elif isinstance(addl, dict):
                    self._validate_node(v, addl, f"{ctx}.{k}", errors)

        if "not" in node and isinstance(node["not"], dict):
            sub_errs: List[str] = []
            self._validate_node(val, node["not"], ctx, sub_errs)
            if not sub_errs:
                errors.append(f"{ctx}: value must NOT match 'not' subschema")

        if "allOf" in node:
            for idx, sub in enumerate(node["allOf"]):
                self._validate_node(val, sub, f"{ctx}/allOf[{idx}]", errors)

        if "if" in node and "then" in node:
            if_errs: List[str] = []
            self._validate_node(val, node["if"], f"{ctx}/if", if_errs)
            if not if_errs:
                self._validate_node(val, node["then"], f"{ctx}/then", errors)


def _check_json_schema_subset(node: Any, schema_path: Path, loc: str = "$") -> None:
    if not isinstance(node, dict):
        raise SchemaSubsetError(f"{schema_path}: schema node at {loc} must be an object")
    for k, v in node.items():
        if k in FORBIDDEN_JSON_KEYWORDS:
            raise SchemaSubsetError(f"{schema_path}: forbidden JSON Schema keyword '{k}' at {loc}")
        if k not in ALLOWED_JSON_KEYWORDS:
            raise SchemaSubsetError(f"{schema_path}: unsupported JSON Schema keyword '{k}' at {loc}")
        if k in ("properties", "$defs"):
            if not isinstance(v, dict):
                raise SchemaSubsetError(f"{schema_path}: '{k}' at {loc} must be an object")
            for sub_name, sub_schema in v.items():
                _check_json_schema_subset(sub_schema, schema_path, f"{loc}.{k}.{sub_name}")
        elif k in ("items", "if", "then", "not"):
            _check_json_schema_subset(v, schema_path, f"{loc}.{k}")
        elif k == "additionalProperties" and isinstance(v, dict):
            _check_json_schema_subset(v, schema_path, f"{loc}.additionalProperties")
        elif k == "allOf":
            if not isinstance(v, list):
                raise SchemaSubsetError(f"{schema_path}: 'allOf' at {loc} must be an array")
            for i, sub in enumerate(v):
                _check_json_schema_subset(sub, schema_path, f"{loc}.allOf[{i}]")


def compile_json_schema(schema_path: Path | str) -> JsonSchemaValidator:
    p = Path(schema_path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SchemaSubsetError(f"{p}: failed to parse JSON Schema: {exc}") from exc
    _check_json_schema_subset(raw, p)
    return JsonSchemaValidator(raw, source_name=str(p))


def _check_ref(
    ref_val: Optional[str],
    allowed: Set[str],
    kind: str,
    ctx: str,
    errors: List[str],
) -> None:
    if not ref_val:
        return
    if ref_val not in allowed:
        errors.append(f"{ctx}: dangling {kind} '{ref_val}' (not found in {sorted(allowed)[:10]})")


def check_cross_file_refs(data_dir: Path | str) -> List[str]:
    """Verify cross-file ID references and schematic.xsd invariants across inputs/ and generated/ XMLs."""
    base = Path(data_dir)
    errors: List[str] = []

    part_ids: Set[str] = set()
    part_pin_pairs: Dict[str, Set[Tuple[str, str]]] = {}
    for p in sorted((base / "inputs" / "parts").glob("*.part.xml")):
        root = ET.fromstring(p.read_bytes())
        pid = root.attrib.get("id")
        if pid:
            part_ids.add(pid)
            pairs: Set[Tuple[str, str]] = set()
            for pp in root.findall("./pin_pairs/pin_pair"):
                sa = (pp.attrib.get("side_a") or "").strip().upper()
                sb = (pp.attrib.get("side_b") or "").strip().upper()
                if sa and sb:
                    pairs.add((sa, sb))
                    pairs.add((sb, sa))
            part_pin_pairs[pid] = pairs

    soc_pads: Dict[str, Set[str]] = {}
    soc_domains: Dict[str, Set[str]] = {}
    soc_ctrls: Dict[str, Set[str]] = {}
    soc_modules: Dict[str, Set[str]] = {}
    soc_pipelines: Dict[str, Set[str]] = {}

    for p in sorted((base / "generated" / "socs").glob("*.soc.xml")):
        root = ET.fromstring(p.read_bytes())
        sid = root.attrib.get("id", "")
        if not sid:
            continue
        soc_pads[sid] = {el.attrib["name"] for el in root.findall("./pads/pad") if el.attrib.get("name")}
        soc_domains[sid] = {
            el.attrib["power_domain"]
            for el in root.findall("./pads/pad")
            if el.attrib.get("power_domain")
        }
        soc_ctrls[sid] = {
            el.attrib["id"] for el in root.findall("./controllers/controller") if el.attrib.get("id")
        }
        soc_modules[sid] = {
            el.attrib["id"]
            for el in root.findall("./internal_modules/internal_module")
            if el.attrib.get("id")
        }
        soc_pipelines[sid] = {
            el.attrib["id"] for el in root.findall("./pipelines/pipeline") if el.attrib.get("id")
        }
        # Also verify internal pad/pipeline refs inside soc.xml
        for alt in root.findall("./pads/pad/alt"):
            _check_ref(alt.attrib.get("controller_ref"), soc_ctrls[sid], "soc alt controller_ref", str(p), errors)
        for pipe in root.findall("./pipelines/pipeline"):
            _check_ref(
                pipe.attrib.get("head_controller_ref"),
                soc_ctrls[sid],
                "soc pipeline head_controller_ref",
                str(p),
                errors,
            )

        bw = root.find("./boot_and_wdt")
        if bw is not None:
            _check_ref(
                bw.attrib.get("internal_watchdog"),
                soc_ctrls[sid],
                "soc boot_and_wdt/@internal_watchdog",
                str(p),
                errors,
            )

    board_info: Dict[Tuple[str, str], Tuple[str, Set[str], Set[str], Set[str]]] = {}
    for p in sorted((base / "generated" / "boards").glob("*/*.board.xml")):
        root = ET.fromstring(p.read_bytes())
        bid = root.attrib.get("id", "")
        rev = root.attrib.get("revision", "")
        soc_ref = root.attrib.get("soc_ref", "")
        ctx = str(p)
        if bid and p.parent.name != bid:
            errors.append(f"{ctx}: board directory name '{p.parent.name}' != @id '{bid}'")
        if rev and p.stem != f"{rev}.board":
            errors.append(f"{ctx}: board filename '{p.name}' != '{rev}.board.xml'")
        if soc_ref not in soc_pads:
            errors.append(f"{ctx}: dangling soc_ref '{soc_ref}'")
            continue

        pads = soc_pads[soc_ref]
        ctrls = soc_ctrls[soc_ref]
        mods = soc_modules[soc_ref]
        pipes = soc_pipelines[soc_ref]

        occ_ids = {el.attrib["id"] for el in root.findall("./onboard_occupied/item") if el.attrib.get("id")}
        exp_ids = {
            el.attrib["id"]
            for el in root.findall("./onboard_occupied/item")
            if el.attrib.get("id") and el.attrib.get("init_role") == "io_expander"
        }
        ctrl_ids = {el.attrib["id"] for el in root.findall("./onboard_controls/control") if el.attrib.get("id")}
        rail_ids = {el.attrib["id"] for el in root.findall("./power_rails/rail") if el.attrib.get("id")}
        clock_ids = {el.attrib["id"] for el in root.findall("./board_clocks/clock") if el.attrib.get("id")}
        bridge_ids = {el.attrib["id"] for el in root.findall("./board_bridges/bridge") if el.attrib.get("id")}
        conn_ids = {el.attrib["id"] for el in root.findall("./connectors/connector") if el.attrib.get("id")}
        board_mod_ids = {
            el.attrib["id"] for el in root.findall("./internal_modules/module") if el.attrib.get("id")
        }
        cg_ids = {
            el.attrib["id"] for el in root.findall("./conflict_groups/conflict_group") if el.attrib.get("id")
        }
        resource_ids = occ_ids | ctrl_ids | rail_ids | clock_ids | bridge_ids
        target_ids = conn_ids | board_mod_ids

        board_info[(bid, rev)] = (soc_ref, exp_ids, rail_ids, conn_ids)

        # Connector refs
        for conn in root.findall("./connectors/connector"):
            cid = conn.attrib.get("id", "?")
            cctx = f"{ctx}:connector[{cid}]"
            for item in conn.findall("./prerequisite_refs/ref_item"):
                _check_ref(item.attrib.get("ref"), resource_ids, "prerequisite_refs", cctx, errors)
            for item in conn.findall("./power_rail_refs/ref_item"):
                _check_ref(item.attrib.get("ref"), rail_ids, "power_rail_refs", cctx, errors)
            for item in conn.findall("./pipeline_refs/pipeline_ref_item"):
                _check_ref(item.attrib.get("ref"), pipes, "pipeline_ref_item/@ref", cctx, errors)
            for item in conn.findall("./controller_refs/controller_item"):
                _check_ref(item.attrib.get("ref"), ctrls, "controller_item/@ref", cctx, errors)
            fpc = conn.find("./fpc_meta")
            if fpc is not None:
                _check_ref(fpc.attrib.get("i2c_controller_ref"), ctrls, "fpc_meta/@i2c_controller_ref", cctx, errors)
                _check_ref(fpc.attrib.get("clock_ref"), clock_ids, "fpc_meta/@clock_ref", cctx, errors)
            for bus in conn.findall("./slot_meta/bus"):
                _check_ref(bus.attrib.get("controller_ref"), ctrls, "slot_meta/bus/@controller_ref", cctx, errors)
                _check_ref(bus.attrib.get("clock_ref"), clock_ids, "slot_meta/bus/@clock_ref", cctx, errors)
            for sig in conn.findall("./control_signals/signal"):
                _check_ref(sig.attrib.get("soc_pad"), pads, "control_signal/@soc_pad", cctx, errors)
                _check_ref(sig.attrib.get("expander_ref"), exp_ids, "control_signal/@expander_ref", cctx, errors)
            for pin in conn.findall("./pins/pin"):
                pnum = pin.attrib.get("number", "?")
                pctx = f"{cctx}:pin[{pnum}]"
                _check_ref(pin.attrib.get("soc_pad"), pads, "pin/@soc_pad", pctx, errors)
                _check_ref(pin.attrib.get("expander_ref"), exp_ids, "pin/@expander_ref", pctx, errors)
                for pref in pin.findall("./part_refs/part_ref_item"):
                    _check_ref(pref.attrib.get("ref"), part_ids, "part_ref_item/@ref", pctx, errors)
                for cgref in pin.findall("./conflict_group_refs/ref_item"):
                    _check_ref(cgref.attrib.get("ref"), cg_ids, "conflict_group_refs", pctx, errors)

        # Internal modules
        for mod in root.findall("./internal_modules/module"):
            mctx = f"{ctx}:module[{mod.attrib.get('id', '?')}]"
            _check_ref(mod.attrib.get("soc_module_ref"), mods, "soc_module_ref", mctx, errors)
            for ritem in mod.findall("./supply_rail_refs/rail_ref_item"):
                _check_ref(ritem.attrib.get("ref"), rail_ids, "supply_rail_refs", mctx, errors)

        # Slot allocations
        for alloc in root.findall("./slot_allocations/allocation"):
            _check_ref(
                alloc.attrib.get("owner_target_ref"),
                target_ids,
                "owner_target_ref",
                f"{ctx}:slot[{alloc.attrib.get('slot', '?')}]",
                errors,
            )

        # Occupied, controls, rails, clocks, bridges
        for occ in root.findall("./onboard_occupied/item"):
            octx = f"{ctx}:occupied[{occ.attrib.get('id', '?')}]"
            _check_ref(occ.attrib.get("controller_ref"), ctrls, "controller_ref", octx, errors)
            _check_ref(occ.attrib.get("power_rail_ref"), rail_ids, "power_rail_ref", octx, errors)
            for dep in occ.findall("./depends_on_refs/ref_item"):
                _check_ref(dep.attrib.get("ref"), resource_ids, "depends_on_refs", octx, errors)

        for ctrl in root.findall("./onboard_controls/control"):
            _check_ref(
                ctrl.attrib.get("controller_ref"),
                ctrls,
                "control/@controller_ref",
                f"{ctx}:control[{ctrl.attrib.get('id', '?')}]",
                errors,
            )

        for rail in root.findall("./power_rails/rail"):
            rctx = f"{ctx}:rail[{rail.attrib.get('id', '?')}]"
            _check_ref(rail.attrib.get("pmic_ref"), occ_ids, "pmic_ref", rctx, errors)
            _check_ref(rail.attrib.get("controller_ref"), ctrls, "controller_ref", rctx, errors)
            _check_ref(rail.attrib.get("power_rail_ref"), rail_ids, "power_rail_ref", rctx, errors)
            for dep in rail.findall("./depends_on_refs/ref_item"):
                _check_ref(dep.attrib.get("ref"), resource_ids, "depends_on_refs", rctx, errors)
            for tgt in rail.findall("./shared_targets/ref_item"):
                _check_ref(tgt.attrib.get("ref"), target_ids, "shared_targets", rctx, errors)

        for clk in root.findall("./board_clocks/clock"):
            kctx = f"{ctx}:clock[{clk.attrib.get('id', '?')}]"
            _check_ref(clk.attrib.get("controller_ref"), ctrls, "controller_ref", kctx, errors)
            _check_ref(clk.attrib.get("power_rail_ref"), rail_ids, "power_rail_ref", kctx, errors)
            for dep in clk.findall("./depends_on_refs/ref_item"):
                _check_ref(dep.attrib.get("ref"), resource_ids, "depends_on_refs", kctx, errors)

        for br in root.findall("./board_bridges/bridge"):
            bctx = f"{ctx}:bridge[{br.attrib.get('id', '?')}]"
            _check_ref(br.attrib.get("part_ref"), part_ids, "part_ref", bctx, errors)
            _check_ref(br.attrib.get("controller_ref"), ctrls, "controller_ref", bctx, errors)
            _check_ref(br.attrib.get("power_rail_ref"), rail_ids, "power_rail_ref", bctx, errors)
            for dep in br.findall("./depends_on_refs/ref_item"):
                _check_ref(dep.attrib.get("ref"), resource_ids, "depends_on_refs", bctx, errors)

        # Conflict groups & overlay target_connectors
        for cg in root.findall("./conflict_groups/conflict_group"):
            for mem in cg.findall("./members/member"):
                _check_ref(
                    mem.attrib.get("connector_ref"),
                    conn_ids,
                    "conflict_group member/@connector_ref",
                    f"{ctx}:cg[{cg.attrib.get('id', '?')}]",
                    errors,
                )

        for ov in root.findall("./branches/branch/available_overlays/overlay"):
            for cref in ov.findall("./target_connectors/connector_ref"):
                _check_ref(
                    cref.attrib.get("ref"),
                    conn_ids,
                    "overlay target_connectors/connector_ref",
                    f"{ctx}:overlay[{ov.attrib.get('name', '?')}]",
                    errors,
                )

        # system_traits refs
        ee = root.find("./system_traits/identity_eeprom")
        if ee is not None:
            _check_ref(
                ee.attrib.get("i2c_controller_ref"),
                ctrls,
                "identity_eeprom/@i2c_controller_ref",
                ctx,
                errors,
            )
        for swr in root.findall("./system_traits/power_and_suspend/switched_rail_refs/ref_item"):
            _check_ref(swr.attrib.get("ref"), rail_ids, "switched_rail_refs", ctx, errors)

    # Recipes cross-refs & schematic binding info
    recipe_by_board: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for p in sorted((base / "inputs" / "recipes").glob("*.recipe.xml")):
        root = ET.fromstring(p.read_bytes())
        br = root.find("board_recipe")
        if br is None:
            continue
        ctx = str(p)
        bid = br.attrib.get("id", "")
        rev = br.attrib.get("revision", "")
        soc_ref = br.attrib.get("soc_ref", "")
        soc_refdes = br.attrib.get("soc_refdes", "")
        if soc_pads and soc_ref not in soc_pads:
            errors.append(f"{ctx}: dangling soc_ref '{soc_ref}'")
        for bb in br.findall("./bridge_specs/bridge_bind"):
            _check_ref(bb.attrib.get("part_ref"), part_ids, "recipe bridge_bind/@part_ref", ctx, errors)
        if soc_ctrls.get(soc_ref):
            ctrls = soc_ctrls[soc_ref]
            pipes = soc_pipelines[soc_ref]
            for conn in br.findall("./connectors/connector_spec"):
                for item in conn.findall("./pipeline_refs/pipeline_ref_item"):
                    _check_ref(item.attrib.get("ref"), pipes, "recipe pipeline_ref_item/@ref", ctx, errors)
                for item in conn.findall("./controller_refs/controller_item"):
                    _check_ref(item.attrib.get("ref"), ctrls, "recipe controller_item/@ref", ctx, errors)
                fpc = conn.find("./fpc_meta")
                if fpc is not None:
                    _check_ref(fpc.attrib.get("i2c_controller_ref"), ctrls, "recipe i2c_controller_ref", ctx, errors)
            ee = br.find("./physical_traits/eeprom_selector")
            if ee is not None:
                _check_ref(ee.attrib.get("i2c_controller_ref"), ctrls, "recipe eeprom i2c_controller_ref", ctx, errors)

        sch_inp = br.find("./schematic_input")
        sch_rel = sch_inp.attrib.get("path", "") if sch_inp is not None else ""
        sch_path = (base / "inputs" / sch_rel).resolve() if sch_rel else None
        if sch_path is None or not sch_path.is_file():
            errors.append(f"{ctx}: missing schematic_input file '{sch_rel}'")
        extract_conns: Dict[str, Tuple[str, int]] = {}
        for conn in br.findall("./connectors/connector_spec"):
            if conn.attrib.get("extract_pins") == "true":
                cid = conn.attrib.get("id", "")
                refdes = conn.attrib.get("refdes", "")
                pcount_raw = conn.attrib.get("pin_count", "0")
                if not refdes or not pcount_raw.isdigit() or int(pcount_raw) < 1:
                    errors.append(f"{ctx}: connector '{cid}' with extract_pins='true' requires @refdes and @pin_count")
                else:
                    extract_conns[cid] = (refdes, int(pcount_raw))
        exp_ids = {
            item.attrib["id"]
            for item in br.findall("./occupied_specs/item")
            if item.attrib.get("id") and item.attrib.get("init_role") == "io_expander"
        }
        recipe_by_board[(bid, rev)] = {
            "recipe_path": ctx,
            "soc_ref": soc_ref,
            "soc_refdes": soc_refdes,
            "sch_path": sch_path,
            "extract_conns": extract_conns,
            "exp_ids": exp_ids,
        }

    # Schematics cross-file invariants
    checked_sch_paths: Set[Path] = set()
    for p in sorted((base / "inputs" / "schematics").glob("*.sch.xml")):
        checked_sch_paths.add(p.resolve())
        root = ET.fromstring(p.read_bytes())
        ctx = str(p)
        bid = root.attrib.get("board_id", "")
        rev = root.attrib.get("revision", "")
        soc_ref = root.attrib.get("soc_ref", "")
        soc_refdes = root.attrib.get("soc_refdes", "")
        expected_name = f"{bid}-{rev}.sch.xml"
        if bid and rev and p.name != expected_name:
            errors.append(f"{ctx}: schematic filename '{p.name}' != '{expected_name}'")
        rinfo = recipe_by_board.get((bid, rev))
        if rinfo is None:
            errors.append(f"{ctx}: schematic ({bid}, {rev}) has no matching board_recipe")
            continue
        if rinfo["sch_path"] != p.resolve():
            errors.append(
                f"{ctx}: recipe '{rinfo['recipe_path']}' schematic_input/@path '{rinfo['sch_path']}' != '{p.resolve()}'"
            )
        if soc_ref != rinfo["soc_ref"]:
            errors.append(f"{ctx}: schematic @soc_ref '{soc_ref}' != recipe @soc_ref '{rinfo['soc_ref']}'")
        if soc_refdes != rinfo["soc_refdes"]:
            errors.append(f"{ctx}: schematic @soc_refdes '{soc_refdes}' != recipe @soc_refdes '{rinfo['soc_refdes']}'")
        if soc_ref not in soc_pads:
            errors.append(f"{ctx}: dangling soc_ref '{soc_ref}' in schematic")
            continue

        pads = soc_pads[soc_ref]
        req_domains = soc_domains.get(soc_ref, set())
        exp_ids = rinfo["exp_ids"]

        # Invariant 2: all SoC power_domains resolved in <io_domains> without duplicates
        seen_domains: Set[str] = set()
        for dom in root.findall("./io_domains/domain"):
            dname = dom.attrib.get("name", "")
            if dname in seen_domains:
                errors.append(f"{ctx}: duplicate io_domain '{dname}'")
            seen_domains.add(dname)
            for hop in dom.findall("./trace_chain/hop"):
                _check_trace_hop(hop, part_ids, part_pin_pairs, f"{ctx}:io_domain[{dname}]", errors)
        missing_domains = sorted(req_domains - seen_domains)
        if missing_domains:
            errors.append(f"{ctx}: missing SoC power_domain(s) in <io_domains>: {missing_domains}")

        # Invariant 1 & 3 & 4 & 5: connectors, pins, endpoints, trace_chain pin_pairs, diff-pin voltage rule
        sch_conns: Dict[str, ET.Element] = {}
        for conn in root.findall("./connectors/connector"):
            cid = conn.attrib.get("id", "")
            sch_conns[cid] = conn
            if cid not in rinfo["extract_conns"]:
                errors.append(f"{ctx}: schematic connector '{cid}' not declared with extract_pins='true' in recipe")
                continue
            exp_refdes, exp_count = rinfo["extract_conns"][cid]
            if conn.attrib.get("refdes") != exp_refdes:
                errors.append(
                    f"{ctx}:connector[{cid}]: @refdes '{conn.attrib.get('refdes')}' != recipe '{exp_refdes}'"
                )
            if conn.attrib.get("pin_count") != str(exp_count):
                errors.append(
                    f"{ctx}:connector[{cid}]: @pin_count '{conn.attrib.get('pin_count')}' != recipe '{exp_count}'"
                )
            for pin in conn.findall("./pins/pin"):
                pnum = pin.attrib.get("number", "?")
                pctx = f"{ctx}:connector[{cid}]:pin[{pnum}]"
                ekind = pin.attrib.get("endpoint_kind", "")
                _check_ref(pin.attrib.get("soc_pad"), pads, "schematic pin/@soc_pad", pctx, errors)
                _check_ref(pin.attrib.get("expander_ref"), exp_ids, "schematic pin/@expander_ref", pctx, errors)
                if ekind == "soc_pad" and not pin.attrib.get("soc_pad"):
                    errors.append(f"{pctx}: endpoint_kind='soc_pad' requires @soc_pad")
                if ekind == "io_expander" and (
                    not pin.attrib.get("expander_ref") or not pin.attrib.get("expander_line")
                ):
                    errors.append(f"{pctx}: endpoint_kind='io_expander' requires @expander_ref and @expander_line")

                hops = pin.findall("./trace_chain/hop")
                for hop in hops:
                    _check_trace_hop(hop, part_ids, part_pin_pairs, pctx, errors)
                if ekind == "other" and "voltage_mv" in pin.attrib:
                    has_translating_hop = any(
                        h.attrib.get("kind") in ("level_shifter", "bus_buffer", "diode") for h in hops
                    )
                    if not has_translating_hop:
                        errors.append(
                            f"{pctx}: endpoint_kind='other' must omit @voltage_mv unless established by level_shifter/bus_buffer/diode"
                        )

        for req_cid in sorted(rinfo["extract_conns"]):
            if req_cid not in sch_conns:
                errors.append(f"{ctx}: missing extract_pins='true' connector '{req_cid}' from recipe")

    for (bid, rev), rinfo in sorted(recipe_by_board.items()):
        sp = rinfo.get("sch_path")
        if isinstance(sp, Path) and sp.is_file() and sp not in checked_sch_paths:
            errors.append(f"{rinfo['recipe_path']}: referenced schematic '{sp}' was not validated under inputs/schematics/")

    # Observations cross-refs
    for p in sorted((base / "inputs" / "observations").glob("*.obs.xml")):
        root = ET.fromstring(p.read_bytes())
        ctx = str(p)
        bref = root.attrib.get("board_ref", "")
        obs_rev = root.attrib.get("revision", "")
        if board_info:
            if (bref, obs_rev) not in board_info:
                errors.append(f"{ctx}: dangling board_ref '{bref}' revision '{obs_rev}'")
                continue
            soc_ref, exp_ids, _rail_ids, _conn_ids = board_info[(bref, obs_rev)]
            ctrls = soc_ctrls.get(soc_ref, set())
            for b in root.findall("./controller_bindings/binding"):
                _check_ref(b.attrib.get("controller_ref"), ctrls, "obs controller_ref", ctx, errors)
            for exp in root.findall("./expander_bindings/expander"):
                _check_ref(exp.attrib.get("ref"), exp_ids, "obs expander/@ref", ctx, errors)

    return errors


def _check_trace_hop(
    hop: ET.Element,
    part_ids: Set[str],
    part_pin_pairs: Dict[str, Set[Tuple[str, str]]],
    ctx: str,
    errors: List[str],
) -> None:
    hkind = hop.attrib.get("kind", "")
    pref = hop.attrib.get("part_ref")
    order = hop.attrib.get("order", "?")
    hctx = f"{ctx}:hop[{order}]"
    if pref:
        _check_ref(pref, part_ids, "hop/@part_ref", hctx, errors)
    if hkind in ("level_shifter", "bus_buffer"):
        if not pref:
            errors.append(f"{hctx}: hop kind '{hkind}' requires @part_ref")
            return
        if pref in part_pin_pairs:
            in_pin = (hop.attrib.get("in_pin") or "").strip().upper()
            out_pin = (hop.attrib.get("out_pin") or "").strip().upper()
            if (in_pin, out_pin) not in part_pin_pairs[pref]:
                errors.append(
                    f"{hctx}: hop ({in_pin} -> {out_pin}) does not match declared <pin_pairs> of part '{pref}'"
                )


_FORBIDDEN_SKILL_TOKENS: Tuple[str, ...] = (
    "schematic-analyzer",
    "ee-datasheet-master",
    "schematic-cli.py",
    "pdf_tools.py",
    ".agents/skills",
    "tools.cadence",
    "project_indexer",
)


def _collect_strings_with_env(node: ast.AST, str_vars: Dict[str, Set[str]]) -> Set[str]:
    found: Set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            found.add(sub.value)
        elif isinstance(sub, ast.Name) and sub.id in str_vars:
            found.update(str_vars[sub.id])
    return found


def _root_name(node: ast.AST) -> Optional[str]:
    cur = node
    while isinstance(cur, ast.Attribute):
        cur = cur.value
    return cur.id if isinstance(cur, ast.Name) else None


def _is_safe_in_pkg_expr(node: ast.AST, pf_rel: Path, in_pkg_vars: Set[str]) -> bool:
    """Return True only if node clearly resolves to a path inside skill_root."""
    # Allow str(VAR) or VAR / "subdir"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str" and len(node.args) == 1:
        return _is_safe_in_pkg_expr(node.args[0], pf_rel, in_pkg_vars)
    if isinstance(node, ast.Name):
        return node.id in in_pkg_vars
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return (
            _is_safe_in_pkg_expr(node.left, pf_rel, in_pkg_vars)
            and isinstance(node.right, ast.Constant)
            and isinstance(node.right.value, str)
            and not node.right.value.startswith((".", "/"))
            and ".." not in node.right.value
        )
    # Allow Path(__file__).resolve().parent (and .parent once from tests/ or scripts/tools/ -> skill_root)
    dump = ast.dump(node)
    if "__file__" in dump and "resolve" in dump:
        parent_depth = dump.count("attr='parent'")
        # Also allow .parents[1] only when file is at depth 2 inside skill_root (scripts/tools/*.py)
        if "attr='parents'" in dump:
            m_idx = re.search(r"slice=Constant\(value=(\d+)\)", dump)
            if m_idx and int(m_idx.group(1)) <= len(pf_rel.parts) - 1:
                return True
            return False
        return parent_depth <= max(1, len(pf_rel.parts) - 1)
    # Allow VAR.parent only when pf_rel depth >= 2 and VAR is not already SKILL_ROOT
    if isinstance(node, ast.Attribute) and node.attr == "parent" and isinstance(node.value, ast.Name):
        return node.value.id in in_pkg_vars and "SKILL_ROOT" not in node.value.id and len(pf_rel.parts) >= 2
    if isinstance(node, ast.Attribute) and node.attr == "parents" and isinstance(node.value, ast.Name):
        return False
    return False


def check_cross_skill_isolation(skill_root: Path | str) -> List[str]:
    """Enforce zero external-skill imports, third-party imports, out-of-package sys.path/importlib, and skill CLI subprocess calls."""
    root = Path(skill_root).resolve()
    errors: List[str] = []
    scan_dirs = [root / "scripts", root / "scripts" / "tools", root / "tests"]
    py_files: List[Path] = []
    local_modules: Set[str] = set()
    for sd in scan_dirs:
        if sd.is_dir():
            for pf in sorted(sd.glob("*.py")):
                py_files.append(pf)
                local_modules.add(pf.stem)
    evals_dir = root / "evals"
    if evals_dir.is_dir():
        for pf in sorted(evals_dir.glob("*.py")):
            local_modules.add(pf.stem)

    allowed_tops = frozenset(sys.stdlib_module_names) | local_modules

    for pf in py_files:
        try:
            src = pf.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(pf))
        except (OSError, SyntaxError) as exc:
            errors.append(f"{pf}: failed AST parse for isolation check: {exc}")
            continue

        rel = pf.relative_to(root)
        str_vars: Dict[str, Set[str]] = {}
        in_pkg_vars: Set[str] = set()
        out_of_pkg_vars: Set[str] = set()
        subproc_aliases: Set[str] = set()
        subproc_funcs: Set[str] = set()
        os_aliases: Set[str] = set()
        os_exec_funcs: Set[str] = set()
        importlib_aliases: Set[str] = set()

        # Pass 1: track imports and module/function string definitions
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    as_name = alias.asname or top
                    if top not in allowed_tops:
                        errors.append(f"{rel}:{node.lineno}: forbidden non-stdlib/external import '{alias.name}'")
                    if alias.name == "subprocess":
                        subproc_aliases.add(as_name)
                    elif alias.name == "os":
                        os_aliases.add(as_name)
                    elif top == "importlib":
                        importlib_aliases.add(as_name)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    if top not in allowed_tops:
                        errors.append(f"{rel}:{node.lineno}: forbidden non-stdlib/external import from '{node.module}'")
                    if node.module == "subprocess":
                        for alias in node.names:
                            if alias.name in ("run", "Popen", "call", "check_call", "check_output"):
                                subproc_funcs.add(alias.asname or alias.name)
                    elif node.module == "os":
                        for alias in node.names:
                            if alias.name in ("system", "popen"):
                                os_exec_funcs.add(alias.asname or alias.name)
                    elif top == "importlib":
                        for alias in node.names:
                            importlib_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.Assign):
                vals = _collect_strings_with_env(node.value, str_vars)
                safe_pkg = (
                    not any(tok in s for s in vals for tok in _FORBIDDEN_SKILL_TOKENS)
                    and _is_safe_in_pkg_expr(node.value, rel, in_pkg_vars)
                )
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        if vals:
                            str_vars.setdefault(tgt.id, set()).update(vals)
                        if safe_pkg:
                            in_pkg_vars.add(tgt.id)
                        else:
                            out_of_pkg_vars.add(tgt.id)
            elif isinstance(node, ast.For):
                iter_vals = _collect_strings_with_env(node.iter, str_vars)
                iter_names = {n.id for n in ast.walk(node.iter) if isinstance(n, ast.Name)}
                if (iter_names & out_of_pkg_vars) or any(tok in s for s in iter_vals for tok in _FORBIDDEN_SKILL_TOKENS):
                    if isinstance(node.target, ast.Name):
                        out_of_pkg_vars.add(node.target.id)

        # Pass 2: check sys.path / PYTHONPATH / importlib / subprocess / os.system calls
        for node in ast.walk(tree):
            if isinstance(node, ast.AugAssign):
                if (
                    isinstance(node.target, ast.Attribute)
                    and node.target.attr == "path"
                    and isinstance(node.target.value, ast.Name)
                    and node.target.value.id == "sys"
                ):
                    elems = node.value.elts if isinstance(node.value, (ast.List, ast.Tuple)) else [node.value]
                    for el in elems:
                        if not _is_safe_in_pkg_expr(el, rel, in_pkg_vars):
                            errors.append(f"{rel}:{node.lineno}: forbidden out-of-package sys.path mutation")
                            break
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if (
                        isinstance(tgt, ast.Subscript)
                        and isinstance(tgt.value, ast.Attribute)
                        and tgt.value.attr == "environ"
                        and isinstance(tgt.slice, ast.Constant)
                        and tgt.slice.value == "PYTHONPATH"
                    ):
                        errors.append(f"{rel}:{node.lineno}: forbidden PYTHONPATH mutation")
            elif isinstance(node, ast.Call):
                func = node.func
                # sys.path.insert / append / extend
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr in ("insert", "append", "extend")
                    and isinstance(func.value, ast.Attribute)
                    and func.value.attr == "path"
                    and isinstance(func.value.value, ast.Name)
                    and func.value.value.id == "sys"
                ):
                    path_arg = node.args[1] if func.attr == "insert" and len(node.args) >= 2 else (node.args[0] if node.args else None)
                    if path_arg is None or not _is_safe_in_pkg_expr(path_arg, rel, in_pkg_vars):
                        errors.append(f"{rel}:{node.lineno}: forbidden out-of-package sys.path.{func.attr}()")

                # importlib loader targeting external skill or non-stdlib/non-local module
                is_importlib_call = (
                    isinstance(func, ast.Attribute)
                    and func.attr in ("spec_from_file_location", "import_module")
                    and _root_name(func.value) in importlib_aliases
                ) or (
                    isinstance(func, ast.Name) and func.id in importlib_aliases
                )
                if is_importlib_call:
                    arg_strs = set().union(*(_collect_strings_with_env(a, str_vars) for a in node.args)) if node.args else set()
                    if isinstance(func, ast.Attribute) and func.attr == "import_module" and node.args:
                        mod_strs = _collect_strings_with_env(node.args[0], str_vars)
                        if not mod_strs or any(m.split(".")[0] not in allowed_tops for m in mod_strs):
                            errors.append(f"{rel}:{node.lineno}: forbidden importlib.import_module() target {sorted(mod_strs)}")
                    elif len(node.args) >= 2 and not _is_safe_in_pkg_expr(node.args[1], rel, in_pkg_vars):
                        errors.append(f"{rel}:{node.lineno}: forbidden importlib external-skill load")
                    elif any(tok in s for s in arg_strs for tok in _FORBIDDEN_SKILL_TOKENS):
                        errors.append(f"{rel}:{node.lineno}: forbidden importlib external-skill load")

                # subprocess.* or os.system/popen invoking external skill scripts
                is_subproc_call = (
                    isinstance(func, ast.Attribute)
                    and func.attr in ("run", "Popen", "call", "check_call", "check_output")
                    and isinstance(func.value, ast.Name)
                    and func.value.id in subproc_aliases
                ) or (isinstance(func, ast.Name) and func.id in subproc_funcs)
                is_os_exec = (
                    isinstance(func, ast.Attribute)
                    and func.attr in ("system", "popen")
                    and isinstance(func.value, ast.Name)
                    and func.value.id in os_aliases
                ) or (isinstance(func, ast.Name) and func.id in os_exec_funcs)
                if is_subproc_call or is_os_exec:
                    all_strs: Set[str] = set()
                    for a in node.args:
                        all_strs.update(_collect_strings_with_env(a, str_vars))
                    for kw in node.keywords:
                        all_strs.update(_collect_strings_with_env(kw.value, str_vars))
                    for s in all_strs:
                        if any(tok in s for tok in _FORBIDDEN_SKILL_TOKENS):
                            errors.append(f"{rel}:{node.lineno}: forbidden external-skill subprocess/shell invocation ('{s}')")
                            break

    return errors


def check_cli_isolation(skill_root: Path | str) -> List[str]:
    """Enforce AD-21 / contract.yaml runtime isolation on scripts/cli.py.

    cli.py must have:
    - 0 imports from scripts/tools/* or legacy _* modules
    - 0 imports from xml.*
    - 0 imports from markdown/yaml frontmatter parsers
    - 0 fallback XML parsing references (allow_fallback, load_archive, _xml_archive)
    """
    root = Path(skill_root).resolve()
    cli_path = root / "scripts" / "cli.py"
    if not cli_path.is_file():
        return [f"{cli_path}: missing runtime entrypoint scripts/cli.py"]

    errors: List[str] = []
    try:
        src = cli_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(cli_path))
    except (OSError, SyntaxError) as exc:
        return [f"{cli_path}: failed AST parse: {exc}"]

    tools_dir = root / "scripts" / "tools"
    tools_modules: Set[str] = {"tools"}
    if tools_dir.is_dir():
        tools_modules.update(pf.stem for pf in tools_dir.glob("*.py"))
    legacy_modules = {"_core", "_xml_archive", "_dt_graph", "_probe", "maintain"}
    forbidden_parser_mods = {
        "yaml",
        "pyyaml",
        "ruamel",
        "frontmatter",
        "python_frontmatter",
        "markdown",
        "mistune",
        "markdown_it",
        "commonmark",
        "tomllib",
        "tomli",
    }
    forbidden_local_mods = tools_modules | legacy_modules
    allowed_top_mods: Set[str] = (
        (set(sys.stdlib_module_names) - {"xml", "tomllib"} - forbidden_parser_mods) | {"probe"}
    )

    def _validate_mod_ref(mod_name: str, lineno: int, ctx: str) -> None:
        parts = mod_name.split(".")
        top = parts[0] if parts else ""
        if top in forbidden_local_mods or any(part in forbidden_local_mods for part in parts):
            errors.append(f"scripts/cli.py:{lineno}: forbidden tools/legacy {ctx} '{mod_name}'")
        elif not top or top not in allowed_top_mods:
            errors.append(f"scripts/cli.py:{lineno}: disallowed non-allowlisted {ctx} '{mod_name}'")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _validate_mod_ref(alias.name, node.lineno, "import")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level and node.level > 0:
                if mod:
                    _validate_mod_ref(mod, node.lineno, "relative import")
                else:
                    for alias in node.names:
                        _validate_mod_ref(alias.name, node.lineno, "relative import")
                    if any(a.name not in ("probe",) for a in node.names):
                        errors.append(
                            f"scripts/cli.py:{node.lineno}: disallowed relative import from level={node.level}"
                        )
            else:
                _validate_mod_ref(mod, node.lineno, "from-import")
                top = mod.split(".")[0] if mod else ""
                for alias in node.names:
                    if alias.name in forbidden_local_mods:
                        errors.append(
                            f"scripts/cli.py:{node.lineno}: forbidden tools/legacy symbol '{alias.name}' in from-import '{mod}'"
                        )
                    elif not top:
                        _validate_mod_ref(alias.name, node.lineno, "from-import")
        elif isinstance(node, ast.Name) and node.id in (
            "allow_fallback",
            "load_archive",
            "parse_markdown_frontmatter",
            "ElementTree",
        ):
            errors.append(f"scripts/cli.py:{node.lineno}: forbidden XML/parser symbol '{node.id}'")
        elif isinstance(node, ast.Attribute) and node.attr in (
            "allow_fallback",
            "load_archive",
            "parse_markdown_frontmatter",
            "fromstring",
        ):
            errors.append(f"scripts/cli.py:{node.lineno}: forbidden XML/parser attribute '{node.attr}'")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if "scripts/tools" in val or "_xml_archive" in val or "allow_fallback" in val:
                errors.append(f"scripts/cli.py:{node.lineno}: forbidden tools/XML fallback reference '{val}'")
        elif isinstance(node, ast.Call):
            func = node.func
            is_import_call = (
                (isinstance(func, ast.Attribute) and func.attr == "import_module")
                or (isinstance(func, ast.Name) and func.id in ("import_module", "__import__"))
            )
            if is_import_call:
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    _validate_mod_ref(node.args[0].value, node.lineno, "dynamic import")
                else:
                    errors.append(f"scripts/cli.py:{node.lineno}: non-constant dynamic import call forbidden")

    return errors


def _board_branch_token_pattern() -> re.Pattern[str]:
    """Build dynamically split board/SoC/EEPROM regex so schema.py never trips its own scan."""
    tokens = (
        "rk" + "3576",
        "rk" + "3588",
        "re" + "computer",
        "00" + "57",
        "00" + "50",
        "0x" + "57",
        "0x" + "50",
        "00" + "A0",
        "00" + "B0",
    )
    return re.compile("|".join(re.escape(t) for t in tokens), re.IGNORECASE)


def check_zero_board_branches(skill_root: Path | str) -> List[str]:
    """Enforce OKR-3 / AD-16: 0 board, SoC, or EEPROM-address tokens in scripts/ and scripts/tools/."""
    root = Path(skill_root).resolve()
    pat = _board_branch_token_pattern()
    errors: List[str] = []
    for scan_dir in (root / "scripts", root / "scripts" / "tools"):
        if not scan_dir.is_dir():
            continue
        for pf in sorted(scan_dir.glob("*.py")):
            rel = pf.relative_to(root).as_posix()
            try:
                lines = pf.read_text(encoding="utf-8").splitlines()
            except OSError as exc:
                errors.append(f"{rel}: failed to read: {exc}")
                continue
            for idx, line in enumerate(lines, start=1):
                m = pat.search(line)
                if m:
                    errors.append(f"{rel}:{idx}: board/SoC/EEPROM-specific token '{m.group(0)}' violates OKR-3")
    return errors


_ALLOWED_PROBE_CMDS = frozenset({"uname", "dpkg-query", "findmnt", "lsmod"})
_FORBIDDEN_PROBE_CMDS = (
    "armbian-ota",
    "i2cdetect",
    "i2cset",
    "i2cget",
    "gpioset",
    "fw_setenv",
    "dtc",
    "armbian-add-overlay",
)
_FORBIDDEN_PROBE_CMD_PAT = re.compile(
    "|".join(rf"(?<![A-Za-z0-9_-]){re.escape(c)}(?![A-Za-z0-9_-])" for c in _FORBIDDEN_PROBE_CMDS)
)


def check_probe_isolation(skill_root: Path | str) -> List[str]:
    """Enforce AD-8 / AD-21 / AD-26 / E02-REQ-16a isolation on scripts/probe.py.

    probe.py must have:
    - 0 intra-package, relative, dynamic, or non-stdlib imports
    - 0 sys.path / PYTHONPATH mutations
    - 0 catalog.json reads or references
    - 0 board, SoC, or I2C EEPROM tokens
    - 0 shell=True / os.system / os.popen calls
    - 0 forbidden bus-write/probe commands or non-whitelisted subprocess commands
    """
    root = Path(skill_root).resolve()
    probe_path = root / "scripts" / "probe.py"
    if not probe_path.is_file():
        return [f"{probe_path}: missing runtime probe entrypoint scripts/probe.py"]

    errors: List[str] = []
    try:
        src = probe_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(probe_path))
    except (OSError, SyntaxError) as exc:
        return [f"scripts/probe.py: failed AST parse: {exc}"]

    local_mods: Set[str] = {"cli", "probe", "tools", "maintain", "_core", "_xml_archive", "_dt_graph", "_probe"}
    tools_dir = root / "scripts" / "tools"
    if tools_dir.is_dir():
        local_mods.update(pf.stem for pf in tools_dir.glob("*.py"))
    stdlib_only = frozenset(sys.stdlib_module_names) - local_mods

    subproc_aliases: Set[str] = set()
    subproc_funcs: Set[str] = set()
    subproc_shell_funcs: Set[str] = set()
    os_aliases: Set[str] = set()
    os_exec_funcs: Set[str] = set()

    def _is_forbidden_os_exec_name(name: str) -> bool:
        return name in ("system", "popen") or name.startswith(("exec", "spawn", "posix_spawn"))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                as_name = alias.asname or top
                if top in local_mods:
                    errors.append(f"scripts/probe.py:{node.lineno}: forbidden intra-package import '{alias.name}'")
                elif top not in stdlib_only:
                    errors.append(f"scripts/probe.py:{node.lineno}: forbidden non-stdlib import '{alias.name}'")
                if alias.name == "subprocess":
                    subproc_aliases.add(as_name)
                elif alias.name == "os":
                    os_aliases.add(as_name)
                elif top == "importlib":
                    errors.append(f"scripts/probe.py:{node.lineno}: forbidden dynamic import module '{alias.name}'")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level and node.level > 0:
                errors.append(f"scripts/probe.py:{node.lineno}: forbidden relative import from '{mod}'")
            else:
                top = mod.split(".")[0]
                if top in local_mods:
                    errors.append(f"scripts/probe.py:{node.lineno}: forbidden intra-package from-import '{mod}'")
                elif top not in stdlib_only:
                    errors.append(f"scripts/probe.py:{node.lineno}: forbidden non-stdlib from-import '{mod}'")
                if mod == "subprocess":
                    for alias in node.names:
                        if alias.name in ("run", "Popen", "call", "check_call", "check_output"):
                            subproc_funcs.add(alias.asname or alias.name)
                        elif alias.name in ("getoutput", "getstatusoutput"):
                            subproc_shell_funcs.add(alias.asname or alias.name)
                elif mod == "os":
                    for alias in node.names:
                        if _is_forbidden_os_exec_name(alias.name):
                            os_exec_funcs.add(alias.asname or alias.name)
                elif top == "importlib":
                    errors.append(f"scripts/probe.py:{node.lineno}: forbidden dynamic from-import '{mod}'")
        elif isinstance(node, ast.AugAssign):
            if (
                isinstance(node.target, ast.Attribute)
                and node.target.attr == "path"
                and isinstance(node.target.value, ast.Name)
                and node.target.value.id == "sys"
            ):
                errors.append(f"scripts/probe.py:{node.lineno}: forbidden sys.path mutation")
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if (
                    isinstance(tgt, ast.Attribute)
                    and tgt.attr == "path"
                    and isinstance(tgt.value, ast.Name)
                    and tgt.value.id == "sys"
                ):
                    errors.append(f"scripts/probe.py:{node.lineno}: forbidden sys.path assignment")
                elif (
                    isinstance(tgt, ast.Subscript)
                    and isinstance(tgt.value, ast.Attribute)
                    and tgt.value.attr == "environ"
                    and isinstance(tgt.slice, ast.Constant)
                    and tgt.slice.value == "PYTHONPATH"
                ):
                    errors.append(f"scripts/probe.py:{node.lineno}: forbidden PYTHONPATH mutation")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if "catalog.json" in val.lower():
                errors.append(f"scripts/probe.py:{node.lineno}: forbidden catalog.json reference '{val}'")
            m_cmd = _FORBIDDEN_PROBE_CMD_PAT.search(val)
            if m_cmd:
                errors.append(f"scripts/probe.py:{node.lineno}: forbidden probe command '{m_cmd.group(0)}'")
        elif isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr in ("insert", "append", "extend")
                and isinstance(func.value, ast.Attribute)
                and func.value.attr == "path"
                and isinstance(func.value.value, ast.Name)
                and func.value.value.id == "sys"
            ):
                errors.append(f"scripts/probe.py:{node.lineno}: forbidden sys.path.{func.attr}()")

            is_dyn_imp = (
                (isinstance(func, ast.Attribute) and func.attr == "import_module")
                or (isinstance(func, ast.Name) and func.id in ("import_module", "__import__"))
            )
            if is_dyn_imp:
                errors.append(f"scripts/probe.py:{node.lineno}: forbidden dynamic import call")

            is_os_exec = (
                isinstance(func, ast.Attribute)
                and _is_forbidden_os_exec_name(func.attr)
                and isinstance(func.value, ast.Name)
                and func.value.id in os_aliases
            ) or (isinstance(func, ast.Name) and func.id in os_exec_funcs)
            if is_os_exec:
                errors.append(f"scripts/probe.py:{node.lineno}: forbidden shell-backed/spawn os exec call")

            is_subproc_shell = (
                isinstance(func, ast.Attribute)
                and func.attr in ("getoutput", "getstatusoutput")
                and isinstance(func.value, ast.Name)
                and func.value.id in subproc_aliases
            ) or (isinstance(func, ast.Name) and func.id in subproc_shell_funcs)
            if is_subproc_shell:
                errors.append(f"scripts/probe.py:{node.lineno}: forbidden shell-backed subprocess.{func.attr if isinstance(func, ast.Attribute) else func.id}() call")

            is_subproc = (
                isinstance(func, ast.Attribute)
                and func.attr in ("run", "Popen", "call", "check_call", "check_output")
                and isinstance(func.value, ast.Name)
                and func.value.id in subproc_aliases
            ) or (isinstance(func, ast.Name) and func.id in subproc_funcs)
            if is_subproc:
                for kw in node.keywords:
                    if kw.arg == "shell" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False):
                        errors.append(f"scripts/probe.py:{node.lineno}: forbidden shell=True/non-False in subprocess call")
                if node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, (ast.List, ast.Tuple)) and arg0.elts:
                        first_el = arg0.elts[0]
                        if isinstance(first_el, ast.Constant) and isinstance(first_el.value, str):
                            if first_el.value not in _ALLOWED_PROBE_CMDS:
                                errors.append(
                                    f"scripts/probe.py:{node.lineno}: non-whitelisted probe command '{first_el.value}'"
                                )
                    elif isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                        cmd_tok = arg0.value.strip().split()[0] if arg0.value.strip() else ""
                        if cmd_tok not in _ALLOWED_PROBE_CMDS:
                            errors.append(
                                f"scripts/probe.py:{node.lineno}: non-whitelisted string probe command '{arg0.value}'"
                            )

    token_pat = _board_branch_token_pattern()
    for idx, line in enumerate(src.splitlines(), start=1):
        m = token_pat.search(line)
        if m:
            errors.append(
                f"scripts/probe.py:{idx}: board/SoC/EEPROM-specific token '{m.group(0)}' violates AD-26"
            )

    return errors


def check_data_layout(data_dir: Path | str) -> List[str]:
    """Enforce AD-22 strict directory allowlist under assets/data/."""
    base = Path(data_dir)
    if not base.is_dir():
        return [f"{base}: missing assets/data directory"]

    errors: List[str] = []
    allowed_top = {"inputs", "generated", "samples"}
    for entry in sorted(base.iterdir()):
        if entry.name not in allowed_top or not entry.is_dir():
            errors.append(f"{entry}: disallowed entry in assets/data/ (AD-22 allowlist: {sorted(allowed_top)})")

    inputs_dir = base / "inputs"
    if not inputs_dir.is_dir():
        errors.append(f"{inputs_dir}: missing assets/data/inputs directory")
    else:
        input_rules = {
            "recipes": ".recipe.xml",
            "schematics": ".sch.xml",
            "parts": ".part.xml",
            "observations": ".obs.xml",
        }
        for entry in sorted(inputs_dir.iterdir()):
            if entry.name not in input_rules or not entry.is_dir():
                errors.append(
                    f"{entry}: disallowed entry in assets/data/inputs/ (allowed: {sorted(input_rules)})"
                )
        for sub_name, suffix in input_rules.items():
            sub_dir = inputs_dir / sub_name
            if not sub_dir.is_dir():
                errors.append(f"{sub_dir}: missing required input directory")
                continue
            for f in sorted(sub_dir.iterdir()):
                if not f.is_file() or not f.name.endswith(suffix):
                    errors.append(f"{f}: unexpected entry in inputs/{sub_name}/ (expected *{suffix})")

    gen_dir = base / "generated"
    if not gen_dir.is_dir():
        errors.append(f"{gen_dir}: missing assets/data/generated directory")
    else:
        for entry in sorted(gen_dir.iterdir()):
            if entry.name not in ("socs", "boards") or not entry.is_dir():
                errors.append(f"{entry}: disallowed entry in assets/data/generated/ (allowed: ['boards', 'socs'])")
        socs_dir = gen_dir / "socs"
        if not socs_dir.is_dir():
            errors.append(f"{socs_dir}: missing assets/data/generated/socs directory")
        else:
            for f in sorted(socs_dir.iterdir()):
                if not f.is_file() or not f.name.endswith(".soc.xml"):
                    errors.append(f"{f}: unexpected entry in generated/socs/ (expected *.soc.xml)")
        boards_dir = gen_dir / "boards"
        if not boards_dir.is_dir():
            errors.append(f"{boards_dir}: missing assets/data/generated/boards directory")
        else:
            for bdir in sorted(boards_dir.iterdir()):
                if not bdir.is_dir():
                    errors.append(f"{bdir}: unexpected file in generated/boards/ (expected <board>/ directory)")
                    continue
                for f in sorted(bdir.iterdir()):
                    if not f.is_file() or not f.name.endswith(".board.xml"):
                        errors.append(f"{f}: unexpected entry in generated/boards/{bdir.name}/ (expected *.board.xml)")

    samples_dir = base / "samples"
    if samples_dir.exists():
        if not samples_dir.is_dir():
            errors.append(f"{samples_dir}: samples must be a directory")
        else:
            for f in sorted(samples_dir.iterdir()):
                if not f.is_file() or "probe" not in f.name or not f.name.endswith(".json"):
                    errors.append(f"{f}: unexpected entry in assets/data/samples/ (expected *probe*.json)")

    return errors


def check_upstream_source_files(data_dir: Path | str, upstream_dir: Path | str) -> List[str]:
    """Pure-stdlib check that referenced upstream schematic projects and datasheet PDFs exist and match optional source_sha256."""
    base = Path(data_dir)
    up = Path(upstream_dir)
    errors: List[str] = []

    for p in sorted((base / "inputs" / "schematics").glob("*.sch.xml")):
        root = ET.fromstring(p.read_bytes())
        sp = root.find("./source_project")
        if sp is None:
            errors.append(f"{p}: missing <source_project>")
            continue
        proj_rel = sp.attrib.get("project_path", "")
        proj_path = up / proj_rel
        if not proj_path.exists():
            errors.append(
                f"{p}: missing upstream schematic project '{proj_rel}' under {up} (refresh via schematic-analyzer skill)"
            )
        else:
            exp_sha = sp.attrib.get("source_sha256")
            if exp_sha and proj_path.is_file():
                actual_sha = hashlib.sha256(proj_path.read_bytes()).hexdigest()
                if actual_sha != exp_sha:
                    errors.append(
                        f"{p}: upstream schematic SHA-256 drift for '{proj_rel}' "
                        f"(expected {exp_sha}, got {actual_sha}; refresh via schematic-analyzer skill)"
                    )
        nrel = sp.attrib.get("netlist_dir")
        if nrel and not (up / nrel).is_dir():
            errors.append(f"{p}: missing upstream netlist_dir '{nrel}' under {up}")

    ds_dir = up / "hardware" / "datasheets"
    for p in sorted((base / "inputs" / "parts").glob("*.part.xml")):
        root = ET.fromstring(p.read_bytes())
        ds = root.find("./datasheet")
        if ds is not None and ds.attrib.get("pdf_file"):
            pdf_p = ds_dir / ds.attrib["pdf_file"]
            if not pdf_p.is_file():
                errors.append(f"{p}: missing upstream datasheet PDF '{pdf_p}' (refresh via ee-datasheet-master skill)")
        for cit in root.findall(".//citation"):
            pf = cit.attrib.get("pdf_file")
            if pf:
                pdf_p = ds_dir / pf
                if not pdf_p.is_file():
                    errors.append(f"{p}: missing cited datasheet PDF '{pdf_p}'")

    return errors


def validate_all(schemas_dir: Path, data_dir: Path) -> List[str]:
    """Compile all 9 schemas, validate all data XML/JSON files, and run cross-file ref checks."""
    errors: List[str] = []
    xsd_names = (
        "common.xsd",
        "recipe.xsd",
        "schematic.xsd",
        "part-datasheet.xsd",
        "observation.xsd",
        "soc.xsd",
        "board.xsd",
    )
    validators: Dict[str, XsdValidator] = {}
    for xname in xsd_names:
        xpath = schemas_dir / xname
        try:
            validators[xname] = compile_xsd(xpath)
        except (OSError, ET.ParseError, SchemaSubsetError) as exc:
            errors.append(f"{xpath}: {exc}")

    json_validators: Dict[str, JsonSchemaValidator] = {}
    for jname in ("probe-snapshot.schema.json", "topic-frontmatter.schema.json"):
        jpath = schemas_dir / jname
        try:
            json_validators[jname] = compile_json_schema(jpath)
        except SchemaSubsetError as exc:
            errors.append(f"{jpath}: {exc}")

    if errors:
        return errors

    # Validate XML data directories
    xml_groups = [
        ("recipe.xsd", sorted((data_dir / "inputs" / "recipes").glob("*.recipe.xml"))),
        ("schematic.xsd", sorted((data_dir / "inputs" / "schematics").glob("*.sch.xml"))),
        ("part-datasheet.xsd", sorted((data_dir / "inputs" / "parts").glob("*.part.xml"))),
        ("observation.xsd", sorted((data_dir / "inputs" / "observations").glob("*.obs.xml"))),
        ("soc.xsd", sorted((data_dir / "generated" / "socs").glob("*.soc.xml"))),
        ("board.xsd", sorted((data_dir / "generated" / "boards").glob("*/*.board.xml"))),
    ]
    for xname, files in xml_groups:
        v = validators[xname]
        for f in files:
            errors.extend(v.validate_xml_file(f))

    # Validate probe samples
    pv = json_validators["probe-snapshot.schema.json"]
    for sf in sorted((data_dir / "samples").glob("*probe*.json")):
        errors.extend(pv.validate_file(sf))

    if not errors:
        errors.extend(check_cross_file_refs(data_dir))
    return errors


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="schema.py", description="Closed-world Schema 2.0.0 validator")
    parser.add_argument("--schemas-dir", default=str(Path(__file__).resolve().parents[2] / "assets" / "schemas"))
    parser.add_argument("--data-dir", default=str(Path(__file__).resolve().parents[2] / "assets" / "data"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--validate-xml", nargs=2, metavar=("XSD", "XML"), help="Validate a single XML against XSD")
    mode.add_argument("--validate-json", nargs=2, metavar=("SCHEMA", "JSON"), help="Validate a single JSON")
    mode.add_argument("--check-all", action="store_true", help="Validate all schemas, XMLs, samples, and cross-refs")
    mode.add_argument("--check-isolation", action="store_true", help="Run AST cross-skill zero-coupling gate")
    mode.add_argument("--check-upstream", type=Path, help="Verify upstream schematic/PDF existence and optional source_sha256")
    mode.add_argument("--dump-enums", action="store_true", help="Dump closed enums from common.xsd as JSON")
    args = parser.parse_args(argv)

    if args.dump_enums:
        enums = load_xsd_enums(args.schemas_dir)
        print(json.dumps({k: list(v) for k, v in sorted(enums.items())}, ensure_ascii=False))
        return 0

    if args.check_isolation:
        skill_root = Path(args.schemas_dir).resolve().parents[1]
        errs = check_cross_skill_isolation(skill_root)
        if errs:
            print(json.dumps({"status": "error", "errors": errs}, ensure_ascii=False), file=sys.stderr)
            return 1
        print(json.dumps({"status": "ok", "isolation": str(skill_root)}, ensure_ascii=False))
        return 0

    if args.check_upstream is not None:
        errs = check_upstream_source_files(Path(args.data_dir), args.check_upstream)
        if errs:
            print(json.dumps({"status": "error", "errors": errs}, ensure_ascii=False), file=sys.stderr)
            return 1
        print(json.dumps({"status": "ok", "upstream": str(args.check_upstream)}, ensure_ascii=False))
        return 0

    if args.validate_xml:
        xsd_p, xml_p = args.validate_xml
        try:
            v = compile_xsd(xsd_p)
        except (OSError, ET.ParseError, SchemaSubsetError) as exc:
            print(json.dumps({"status": "error", "errors": [str(exc)]}, ensure_ascii=False), file=sys.stderr)
            return 1
        errs = v.validate_xml_file(xml_p)
        if errs:
            print(json.dumps({"status": "error", "errors": errs}, ensure_ascii=False), file=sys.stderr)
            return 1
        print(json.dumps({"status": "ok", "xml": xml_p}, ensure_ascii=False))
        return 0

    if args.validate_json:
        sch_p, js_p = args.validate_json
        try:
            v = compile_json_schema(sch_p)
        except SchemaSubsetError as exc:
            print(json.dumps({"status": "error", "errors": [str(exc)]}, ensure_ascii=False), file=sys.stderr)
            return 1
        errs = v.validate_file(js_p)
        if errs:
            print(json.dumps({"status": "error", "errors": errs}, ensure_ascii=False), file=sys.stderr)
            return 1
        print(json.dumps({"status": "ok", "json": js_p}, ensure_ascii=False))
        return 0

    errs = validate_all(Path(args.schemas_dir), Path(args.data_dir))
    if errs:
        print(json.dumps({"status": "error", "errors": errs}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"status": "ok", "schemas_dir": args.schemas_dir, "data_dir": args.data_dir}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
