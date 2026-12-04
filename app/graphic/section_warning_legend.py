"""Full OpenSees preview messages in the canvas legend (Qt logical pixels)."""
from html import escape
from math import ceil
import re

from PyQt6.QtCore import QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPen, QTextDocument, QTextOption
from PyQt6.QtWidgets import QApplication, QScrollBar, QStyle
from core.units import unit_registry


def display_length(metres):
    return f"{unit_registry.to_display_length(metres):.5g} {unit_registry.length_unit_name}"


_NUMBER = r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?'
_SI_LENGTH = re.compile(rf'(?<![\w.])({_NUMBER})(?: to ({_NUMBER}))? m\b(?![/²³])')


def _display_message(message):
    if unit_registry.length_unit_name == 'm':
        return message
    def convert(match):
        if match[2] is None:
            return display_length(float(match[1]))
        start = unit_registry.to_display_length(float(match[1]))
        return f"{start:.5g} to {display_length(float(match[2]))}"
    return _SI_LENGTH.sub(convert, message)


def preview_messages(plan):
    """Keep distinct messages, with the inspected frame's reason first."""
    if not plan:
        return ()
    frames = plan.get('frames', ())
    issues = []
    for frame in frames:
        issue = frame.get('integration_error')
        if issue and issue.get('reason'):
            case = plan.get('case_name')
            where = f"{case}, frame " if case else "Frame "
            where += str(frame['element_id'])
            if 'segment' in issue:
                where += f", segment {issue['segment']}"
            issues.append((frame.get('detailed', False), f"{where}: {issue['reason']}"))
    return tuple(dict.fromkeys([msg for focused, msg in issues if focused]
                               + list(plan.get('messages') or ())
                               + [msg for _, msg in issues]))


def _html_text(value):
    return escape(str(value)).replace('\n', '<br>')


def _row_html(row):
    parts = []
    for text, color in row:
        swatch = (f'<span style="color:{QColor.fromRgbF(*color).name()}">&#9632;</span>&nbsp;'
                  if color is not None else '')
        parts.append(swatch + _html_text(text))
    return '&emsp;'.join(parts)


class SectionWarningLegend:
    """Paint the warning text into the framebuffer; scroll only on overflow."""
    def __init__(self, canvas):
        self.canvas = canvas
        self.plan = None
        self.messages = ()
        self.doc = None
        self.content_key = self.size_key = None
        self.bar = None
        self.panel = QRect()

    def messages_for(self, plan):
        if plan is not self.plan:
            self.plan = plan
            self.messages = preview_messages(plan)
        return self.messages

    def hide(self):
        self.panel = QRect()
        self.doc = self.content_key = self.size_key = None
        self.plan, self.messages = None, ()
        if self.bar is not None:
            self.bar.hide()
            self.bar.setValue(0)

    def _document(self, rows, font):
        key = (rows, self.messages, font.key(), self.canvas.logicalDpiY(), unit_registry.length_unit_name)
        if key == self.content_key:
            return
        self.content_key = key
        self.size_key = None
        if self.bar is not None:
            self.bar.setValue(0)
        doc = QTextDocument()
        doc.documentLayout().setPaintDevice(self.canvas)
        doc.setDefaultFont(font)
        doc.setDocumentMargin(0)
        opt = doc.defaultTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        doc.setDefaultTextOption(opt)
        title = '<p style="margin:0 0 5px; color:#222b30"><b>' + _row_html(rows[0]) + '</b></p>'
        messages = ''.join('<p style="margin:4px 0 0; color:#7a391e">' + _html_text(_display_message(msg)) + '</p>'
                           for msg in self.messages)
        fields, notes, keys, directions = [], [], [], []
        for row in rows[1:]:
            if len(row) == 1 and row[0][0] in self.messages:
                continue
            if len(row) == 1 and row[0][0].startswith(('Control:', 'Depth:', 'Strips:')):
                directions.extend(row)
            elif len(row) == 2 and all(color is None for _, color in row):
                fields.append('<tr><td valign="top" style="color:#56616b; padding-right:12px">' +
                              _html_text(row[0][0]) + '</td><td valign="top" style="color:#222b30">' +
                              _html_text(row[1][0]) + '</td></tr>')
            elif all(color is None for _, color in row):
                notes.append('<p style="margin:1px 0; color:#364047">' + _row_html(row) + '</p>')
            else:
                keys.append(row)
        if directions:
            keys.append(directions)
        properties = ('<table cellspacing="0" cellpadding="0">' + ''.join(fields) + '</table>') if fields else ''
        swatches = ''.join('<p style="margin:1px 0; color:#39434b">' + _row_html(row) + '</p>' for row in keys)
        # A narrow viewport should show the diagnostic immediately. Its complete
        # text and then the color key remain accessible by scrolling.
        doc.setHtml(title + messages + ''.join(notes) + properties + swatches)
        self.doc = doc

    def paint(self, painter, rows, w, h, *, left=False):
        if not rows or w <= 0 or h <= 0:
            self.hide()
            return
        font = QFont(painter.font())
        font.setPointSizeF(9.)
        self._document(rows, font)
        if (w, h, left) != self.size_key:
            self.size_key = (w, h, left)
            margin = min(12, w // 20, h // 20)
            width = min(w - 2*margin, 302 if self.messages else 282)
            pad = min(9, width // 12, h // 12)
            x = w - margin - width
            max_height = max(1, min(h - 2*margin, int(h*.60)))
            text_width = max(1, width - 2*pad)
            self.doc.setTextWidth(text_width)
            content_height = ceil(self.doc.size().height())
            height = min(max_height, content_height + 2*pad)
            y = h - margin - height
            if left:
                x = margin
                y = max(margin, y - 150)  # clear the global axis triad
            self.panel = QRect(x, y, width, height)
            scrolls = content_height + 2*pad > max_height
            if scrolls:
                if self.bar is None:
                    self.bar = QScrollBar(Qt.Orientation.Vertical, self.canvas)
                    self.bar.setAccessibleName("Canvas legend messages")
                    self.bar.setToolTip("Scroll to read all canvas legend messages")
                    self.bar.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                    self.bar.valueChanged.connect(lambda _: self.canvas.update())
                extent = self.bar.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, self.bar)
                text_width = max(1, text_width - extent - 5)
                self.doc.setTextWidth(text_width)
                content_height = ceil(self.doc.size().height())
                self.bar.setGeometry(x + width - pad - extent, y + pad, extent, height - 2*pad)
                self.bar.setSingleStep(max(1, self.bar.fontMetrics().lineSpacing()))
                self.bar.setPageStep(max(1, height - 2*pad))
                self.bar.setRange(0, max(0, content_height - self.bar.pageStep()))
                self.bar.show()
            elif self.bar is not None:
                self.bar.hide()
            self.body = QRect(x + pad, y + pad, text_width, max(1, height - 2*pad))

        offset = self.bar.value() if self.bar is not None and not self.bar.isHidden() else 0
        painter.save()
        painter.setPen(QPen(QColor(167, 174, 179), 1))
        painter.setBrush(QColor(255, 255, 255, 248))
        painter.drawRect(self.panel)
        if self.messages:
            painter.fillRect(QRect(self.panel.x(), self.panel.y(), 2, self.panel.height()), QColor(154, 86, 38))
        painter.setClipRect(self.body, Qt.ClipOperation.IntersectClip)
        painter.translate(self.body.x(), self.body.y() - offset)
        self.doc.drawContents(painter, QRectF(0, offset, self.body.width(), self.body.height()))
        painter.restore()
        if self.bar is not None and not self.bar.isHidden():
            # The real child handles dragging and keyboard input. Include its
            # styled track in framebuffer captures, which omit child widgets.
            self.bar.render(painter, self.bar.pos())

    def scroll_wheel(self, event):
        if not self.panel.contains(event.position().toPoint()):
            return False
        if self.bar is not None and not self.bar.isHidden():
            delta = event.pixelDelta().y()
            if not delta:
                delta = event.angleDelta().y() / 120 * QApplication.wheelScrollLines() * self.bar.singleStep()
            self.bar.setValue(round(self.bar.value() - delta))
        event.accept()
        return True
