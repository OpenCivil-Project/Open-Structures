"""
Pre-delete usage checks for Define-menu properties (Materials, Frame
Sections, Area Sections, Link/Support Properties).

Every "Delete Property" button in the various manager dialogs used to
remove the property from its dict with no check for whether anything
in the model still referenced it by name. That silently corrupts frame/
area elements on save+reload (they get dropped, since load resolves
`sec_name` -> `model.sections.get(...)` and skips the element if it's
None), and for links it's worse: `link["prop_name"]` is looked up live
with no fallback anywhere, so an orphaned link property is a bare
KeyError waiting to happen the next time the solver assembles it.

These functions are read-only: they never mutate the model. Each
returns (in_use: bool, message: str). Callers should check `in_use`
first and, if True, show `message` to the user and abort the delete
instead of removing the property.
"""

def _plural(count, noun):
    return f"{count} {noun}{'s' if count != 1 else ''}"

def check_material_in_use(model, material_name):
    """Can a Material named `material_name` be safely deleted?"""
    used_by = []

    sec_count = sum(
        1 for sec in model.sections.values()
        if getattr(sec, "material", None) is not None
        and sec.material.name == material_name
    )
    if sec_count:
        used_by.append(_plural(sec_count, "frame section"))

    area_sec_count = 0
    if hasattr(model, "area_sections"):
        area_sec_count = sum(
            1 for sec in model.area_sections.values()
            if getattr(sec, "material", None) is not None
            and sec.material.name == material_name
        )
    if area_sec_count:
        used_by.append(_plural(area_sec_count, "area section"))

    slab_count = 0
    if hasattr(model, "slabs"):
        slab_count = sum(
            1 for slab in model.slabs.values()
            if getattr(slab, "material", None) is not None
            and slab.material.name == material_name
        )
    if slab_count:
        used_by.append(_plural(slab_count, "slab"))

    if not used_by:
        return False, ""

    msg = (
        f"Material '{material_name}' can't be deleted because it's still "
        f"assigned to {', '.join(used_by)}.\n\n"
        "Reassign or delete those first, then try again."
    )
    return True, msg

def nonprismatic_referencing_section(model, section_name):
    """Return sorted names of NonprismaticSections that reference `section_name`."""
    refs = []
    for name, sec in getattr(model, "sections", {}).items():
        if getattr(sec, "is_nonprismatic", False):
            for seg in getattr(sec, "segments", ()):
                if seg.start_section == section_name or seg.end_section == section_name:
                    refs.append(name)
                    break
    return sorted(refs)


def check_section_in_use(model, section_name):
    """Can a Frame Section named `section_name` be safely deleted?"""
    reasons = []
    count = sum(
        1 for el in model.elements.values()
        if getattr(el, "section", None) is not None
        and el.section.name == section_name
    )
    if count > 0:
        reasons.append(f"assigned to {_plural(count, 'frame member')}")

    np_refs = nonprismatic_referencing_section(model, section_name)
    if np_refs:
        quoted = ", ".join(f"'{n}'" for n in np_refs)
        reasons.append(f"referenced by nonprismatic section(s) {quoted}")

    if not reasons:
        return False, ""

    msg = (
        f"Frame Property '{section_name}' can't be deleted because it's "
        f"still {' and '.join(reasons)}.\n\n"
        "Reassign or delete those first, then try again."
    )
    return True, msg


def check_section_rename_allowed(model, old_name, new_name):
    """Block renaming a prismatic section that is referenced by a nonprismatic section."""
    if not old_name or old_name == new_name:
        return True, ""
    np_refs = nonprismatic_referencing_section(model, old_name)
    if not np_refs:
        return True, ""
    quoted = ", ".join(f"'{n}'" for n in np_refs)
    return False, (
        f"Frame Property '{old_name}' cannot be renamed while it is referenced by "
        f"nonprismatic section(s) {quoted}.\n\n"
        "Editing its dimensions is allowed; keep the section name unchanged or update the nonprismatic section first."
    )


def check_section_material_change_allowed(model, section_name, new_mat_name):
    """Block changing a referenced prismatic section's material if a nonprismatic section would become mixed-material."""
    if not section_name or not new_mat_name:
        return True, ""
    np_refs = nonprismatic_referencing_section(model, section_name)
    if not np_refs:
        return True, ""
    for np_name in np_refs:
        np_sec = model.sections.get(np_name)
        if np_sec is None:
            continue
        other_mats = set()
        for seg in getattr(np_sec, "segments", ()):
            for ref_name in (seg.start_section, seg.end_section):
                if ref_name == section_name:
                    other_mats.add(new_mat_name)
                else:
                    ref_sec = model.sections.get(ref_name)
                    m_name = getattr(getattr(ref_sec, "material", None), "name", None)
                    if m_name:
                        other_mats.add(m_name)
        if len(other_mats) > 1:
            return False, (
                f"Cannot change material of '{section_name}' to '{new_mat_name}' because "
                f"nonprismatic section '{np_name}' requires all segments to share one material."
            )
    return True, ""

def check_area_section_in_use(model, section_name):
    """Can an Area Section named `section_name` be safely deleted?"""
    count = 0
    if hasattr(model, "area_elements"):
        count = sum(
            1 for ae in model.area_elements.values()
            if getattr(ae, "section", None) is not None
            and ae.section.name == section_name
        )
    if count == 0:
        return False, ""

    msg = (
        f"Area Section '{section_name}' can't be deleted because it's "
        f"still assigned to {_plural(count, 'area element')}.\n\n"
        "Reassign or delete those elements first, then try again."
    )
    return True, msg

def check_link_property_in_use(model, prop_name):
    """Can a Link/Support Property named `prop_name` be safely deleted?"""
    count = 0
    if hasattr(model, "links"):
        count = sum(
            1 for link in model.links.values()
            if link.get("prop_name") == prop_name
        )
    if count == 0:
        return False, ""

    msg = (
        f"Link Property '{prop_name}' can't be deleted because it's "
        f"still assigned to {_plural(count, 'link element')}.\n\n"
        "Delete or reassign those links first, then try again."
    )
    return True, msg


def next_unique_name(base: str, existing) -> str:
    """Return 'base1', 'base2', ... that is not in `existing`."""
    idx = 1
    while f"{base}{idx}" in existing:
        idx += 1
    return f"{base}{idx}"


def is_duplicate_name(name: str, existing, original_name: str | None = None) -> bool:
    """True if `name` collides with an entry in `existing` (excluding `original_name`)."""
    if not existing:
        return False
    if original_name is not None and name == original_name:
        return False
    return name in existing
