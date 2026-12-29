"""Render welcome notices and release notes in one Qt rich-text document."""

from html import escape


def build_release_notes_html(notices, releases, colors):
    def text(value):
        return escape(str(value)).replace("\n", "<br />")

    primary = escape(str(colors["text_primary"]))
    secondary = escape(str(colors["text_secondary"]))
    background = escape(str(colors["bg_table_alt"]))
    border = escape(str(colors["border"]))
    blue = escape(str(colors.get("accent", "#4A7FB0")))
    parts = [
        f'<html><body style="font-family: Segoe UI; font-size: 12px; color: {primary};">'
    ]
    if notices:
        parts.append(
            '<table width="100%" border="0" cellspacing="0" cellpadding="0">'
            f'<tr><td width="3" bgcolor="{blue}"></td>'
            f'<td bgcolor="{background}" style="padding: 12px;">'
        )
        for title, detail in notices:
            parts.append(
                f'<p style="margin-top: 6px; margin-bottom: 6px; color: {blue};">'
                f'<b>NOTICE: {text(title)}</b></p>'
                f'<p style="margin-top: 0px; margin-bottom: 12px;">{text(detail)}</p>'
            )
        parts.append('</td></tr></table><p style="margin: 0px;">&nbsp;</p>')

    labels = {"new": "[+] NEW", "fix": "[~] FIX", "impr": "[•] IMPR"}
    for index, release in enumerate(releases):
        if index:
            parts.append(f'<hr color="{border}" />')
        version = str(release["version"])
        if not version.startswith(("v", "V")):
            version = "v" + version
        parts.append(
            f'<p style="margin-top: 8px; margin-bottom: 6px;">'
            f'<span style="font-family: Consolas; font-size: 13px; color: {blue};">'
            f'<b>{text(version)}</b></span>&nbsp;&nbsp;'
            f'<span style="font-family: Consolas; font-size: 11px; color: {secondary};">'
            f'{text(release["date"])}</span></p>'
        )
        for tag, detail in release["items"]:
            label = labels.get(tag, "[•] " + str(tag).upper())
            color = blue if tag == "new" else secondary
            parts.append(
                '<p style="margin-top: 2px; margin-bottom: 2px;">'
                f'<span style="font-family: Consolas; font-weight: bold; color: {color};">'
                f'{text(label)}</span>&nbsp;&nbsp;{text(detail)}</p>'
            )
    parts.append("</body></html>")
    return "".join(parts)
