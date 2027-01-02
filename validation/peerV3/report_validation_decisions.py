"""Render the pinned decision inventory as a PDF; never import or run a solver."""
import argparse
import hashlib
import json
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (KeepTogether, PageBreak, Paragraph, SimpleDocTemplate,
                                Spacer, Table, TableStyle)

HERE = Path(__file__).resolve().parent
INK, MUTED, BLUE = ("#152B38", "#425661", "#125268")


def render(generation):
    if Path(generation).name != generation:
        raise ValueError("Supply a generation name")
    root = HERE / "generations" / generation
    frozen = json.loads((root / "frozen.json").read_text(encoding="utf8"))
    def pinned(name):
        raw = (root / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != frozen["reports"][name]:
            raise ValueError(f"Report hash mismatch: {name}")
        return json.loads(raw)
    rows, counts = pinned("inventory.json"), pinned("counts.json")
    verification = pinned("source_verification.json")
    manifest_hash = hashlib.sha256((root / "frozen.json").read_bytes()).hexdigest()
    if len(rows) != len({r["id"] for r in rows}) or len(rows) != 298:
        raise ValueError("Expected 298 distinct specimen decisions")
    out = HERE / "reports" / generation / "specimen_decisions.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(str(out), pagesize=A4, leftMargin=19*mm, rightMargin=19*mm,
                            topMargin=20*mm, bottomMargin=18*mm, title="PEER V3 | Specimen decisions",
                            author="OpenCivil", pageCompression=1)
    def style(name, size, leading, color=INK, bold=False, after=3):
        return ParagraphStyle(name, fontName="Helvetica-Bold" if bold else "Helvetica",
                              fontSize=size, leading=leading, textColor=colors.HexColor(color),
                              alignment=TA_LEFT, spaceAfter=after)
    title, heading, body, smaller = (style("title",25,30,BLUE,True,12), style("head",12,15,BLUE,True,3),
                                     style("body",9.5,13,after=5), style("small",8,10,MUTED,False,3))
    def safe(text):
        return escape(str(text)).replace("\n"," ")
    def p(text, fmt=body):
        return Paragraph(safe(text),fmt)
    def field(label, text):
        return Paragraph("<b>"+safe(label)+":</b> "+safe(text),body)
    story = [p("PEER V3 | Specimen decisions",title), p(generation,heading),
             p("Decisions frozen before analysis. This report accounts for the 298 records whose original PEER failure label is Flexure. It reports preparation and model construction; there are no validation scores here."),
             Spacer(1,5*mm)]
    stats = [["Source manifest entries","416"],["Flexure records",str(len(rows))],
             ["Pending / unsupported",f"{counts['disposition']['pending']} / {counts['disposition']['unsupported']}"],
             ["Distributed Lobatto / single end Radau",f"{counts['integration']['Lobatto']} / {counts['integration']['CantileverRadau']}"],
             ["Separate bond springs emitted",str(sum(len(r['mechanisms']['bond'].get('emitted_interfaces',[])) for r in rows))],
             ["Integration stations read back",str(counts['native_readback']['stations'])],
             ["Chronological runnable source pairs",f"{verification['checked']['chronological_pairs_checked']:,}"]]
    table=Table(stats,colWidths=[95*mm,55*mm],hAlign="LEFT")
    table.setStyle(TableStyle([("ROWBACKGROUNDS",(0,0),(-1,-1),[colors.HexColor("#EAF3F3"),colors.white]),
                               ("FONTNAME",(1,0),(1,-1),"Helvetica-Bold"),("FONTSIZE",(0,0),(-1,-1),10),
                               ("TOPPADDING",(0,0),(-1,-1),5),("BOTTOMPADDING",(0,0),(-1,-1),5)]))
    story.extend([table,Spacer(1,7*mm),p("How to read the decisions",heading),
                  p("Pending means the model and its emitted section, stations and weights passed preflight. The future worker must still demonstrate equilibrium at each accepted increment and complete the original sequence. Unsupported means a recorded source or modeling limit prevents a validation attempt."),
                  p("A single hinge needs a documented rigid-base cantilever, a supported length estimate and a positive remaining span. A cantilever-shaped equivalent model alone is insufficient. Optional bond slip needs independent evidence of fully anchored bars and adjoining concrete strength or measured yield slip. Missing inputs remain missing."),
                  p("Station positions are measured from element I. Weights are lengths; both lists are in metres and rounded for print. Each Radau end region spans four times its effective Lp. Exact commands, measured inputs, evidence and hashes are in inventory.json, specimen_decisions.csv and each specimen's audit."),
                  field("Frozen manifest SHA-256",manifest_hash), PageBreak()])
    def vector(vals): return ", ".join(f"{v:.7g}" for v in vals)
    for r in rows:
        m, src = r["mechanisms"], r["source"]
        h, bond, integ = m["hinge"], m["bond"], m["integration"]
        header=p(f"PEER #{r['id']}   {r['name']}",heading)
        block=[header,field("Disposition",r["status"]+" | "+(r["reason"] or "One frozen validation recipe.")),
               field("Source configuration",m["source"]["configuration"])]
        detail=f"Applicability {h['applicability']}; requested {h['requested']}; applied {h['applied']}. {h['reason']}"
        if h.get("estimated_Lp_m") is not None:
            detail+=f" Estimated Lp {h['estimated_Lp_m']:.7g} m; shear span {h['shear_span_m']:.7g} m. No measured hinge length."
        if h.get("end"):
            detail+=f" Selected member end {h['end']}."
        block.extend([field("Single hinge",detail),
                      field("Bond_SP01",f"Applicability {bond['applicability']}; requested {bond['requested']}; applied {bond['applied']}. {bond['reason']}")])
        for e in integ["receipts"]:
            s=e["native_section"]
            support=(f" | support {e['supported_end']} (node {e['physical_support_node']})" if e.get("supported_end") else "")
            block.extend([field("Emitted member",f"{e['member']} | {e['emitted_rule']}{support} | {s['element_type']} | {s['fiber_count']} {s['mesh']} fibers per station; steel tag {s['steel_tag']}."),
                          field("Stations / weights (m)",vector(e["stations_m"])+" / "+vector(e["weights_m"]))])
        if not integ["receipts"]: block.append(field("Integration","No element emitted."))
        else: block.append(field("Emitted materials",r["materials"]))
        block.extend([field("Equilibrium",m["equilibrium"]["applied"]),
                      p(f"Evidence: {m['source']['citation'] or 'Original PEER record'}; {src['paths'][0]}; {src['xml_crosscheck']['member']}.",smaller),
                      Spacer(1,3*mm)])
        story.append(KeepTogether(block))
    def footer(canvas,d):
        width,height=A4
        canvas.setFont("Helvetica",8);canvas.setFillColor(colors.HexColor(MUTED))
        canvas.drawString(19*mm,height-12*mm,"OpenCivil / PEER V3    "+generation)
        canvas.drawRightString(width-19*mm,10*mm,f"Specimen decisions    {d.page}")
    doc.build(story,onFirstPage=footer,onLaterPages=footer)
    return out


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--generation",required=True)
    print(render(p.parse_args().generation))
