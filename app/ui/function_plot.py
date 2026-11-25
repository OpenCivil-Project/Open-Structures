"""Shared plot presentation for acceleration and response spectrum functions."""

import weakref

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure

from app.ui.theme import (
    COLORS, SIZES, PlotNavigator, on_theme_changed, off_theme_changed,
    style_plot_axes,
)


class FunctionPlot(QWidget):
    """App controls and theme styling around an ordinary Matplotlib axes.

    Arrays are used as supplied; this widget only controls their presentation.
    Styling a plot never regenerates its data or changes its current view.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._x = np.array([])
        self._y = np.array([])
        self._line = None
        self._zero = None
        self._message = None
        self._color = None
        self._cursor_labels = ("x", "", "y", "")
        self._decimated = False       # line currently shows a pixel-column envelope
        self._frozen = False          # constrained layout already applied for this view
        self._last_cursor = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        header = QHBoxLayout()
        labels = QVBoxLayout()
        labels.setSpacing(3)
        self.header_title = QLabel("Function")
        font = self.header_title.font()
        font.setPointSize(11)
        font.setBold(True)
        self.header_title.setFont(font)
        self.header_title.setTextFormat(Qt.TextFormat.PlainText)
        self.subtitle = QLabel()
        self.subtitle.setObjectName("hint")
        self.subtitle.setTextFormat(Qt.TextFormat.PlainText)
        self.subtitle.setWordWrap(True)
        labels.addWidget(self.header_title)
        labels.addWidget(self.subtitle)
        header.addLayout(labels, stretch=1)
        self.btn_fit = QPushButton("Fit")
        self.btn_fit.setObjectName("secondary")
        self.btn_fit.setToolTip("Show the full curve (or double-click the plot)")
        self.btn_save = QPushButton("Save Image…")
        self.btn_save.setObjectName("secondary")
        self.btn_save.clicked.connect(self.save_image)
        header.addWidget(self.btn_fit)
        header.addWidget(self.btn_save)
        layout.addLayout(header)

        self.figure = Figure(figsize=(6, 4), dpi=100, layout="constrained")
        self.figure.get_layout_engine().set(w_pad=0.10, h_pad=0.08)
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.canvas.setMinimumSize(320, 300)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.canvas.setToolTip("Mouse wheel: zoom  ·  Drag: pan  ·  Double-click: fit")
        self.ax = self.figure.add_subplot(111)
        self.nav = PlotNavigator(self.canvas, self.ax)
        self.btn_fit.clicked.connect(self.nav.reset_view)
        self.canvas.mpl_connect("motion_notify_event", self._on_mouse_move)
        # Speed: draw only what is visible, and stop re-running the layout solver
        # on every zoom/pan redraw (it is re-armed on resize, restyle and new data).
        self.ax.callbacks.connect("xlim_changed", self._on_xlim)
        self.canvas.mpl_connect("draw_event", self._freeze_layout)
        self.canvas.mpl_connect("resize_event", self._on_resize)
        layout.addWidget(self.canvas, stretch=1)

        footer = QHBoxLayout()
        self.lbl_cursor = QLabel()
        self.lbl_cursor.setObjectName("hint")
        self.lbl_cursor.setMinimumWidth(180)
        self.lbl_cursor.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_stats = QLabel()
        self.lbl_stats.setObjectName("hint")
        self.lbl_stats.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_stats.setWordWrap(True)
        self.lbl_stats.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        footer.addWidget(self.lbl_cursor)
        footer.addWidget(self.lbl_stats, stretch=1)
        layout.addLayout(footer)

        # A weak callback permits destruction even if the dialog is never shown.
        ref = weakref.ref(self)

        def theme_changed(_name):
            widget = ref()
            if widget is not None:
                widget.refresh_theme()

        self._theme_callback = theme_changed
        on_theme_changed(theme_changed)
        # A Python slot on QObject.destroyed can run while SIP is collecting
        # this widget's Matplotlib/Qt cycles (desktop Python 3.10 access violation).
        # Finalization needs only the plain Python registry, never a Qt callback.
        self._theme_finalizer = weakref.finalize(self, off_theme_changed, theme_changed)
        self.empty("", "")


    # ------------------------------------------------------------------
    # interaction speed
    # ------------------------------------------------------------------
    def _relayout(self):
        """Let constrained layout run on the next draw, then freeze it again."""
        self._frozen = False
        self.figure.set_layout_engine("constrained", w_pad=0.10, h_pad=0.08)

    def _freeze_layout(self, _event=None):
        if not self._frozen:
            self._frozen = True
            self.figure.set_layout_engine("none")     # keeps the computed positions

    def _on_resize(self, _event=None):
        self._relayout()
        self._update_view()

    def _on_xlim(self, _ax=None):
        self._update_view()

    def _update_view(self):
        """Give the line only the visible samples; long records are reduced to a
        min/max envelope per pixel column, so peaks survive and drawing stays fast."""
        if self._line is None or self._x.size < 2:
            return
        x, y = self._x, self._y
        lo, hi = sorted(self.ax.get_xlim())
        i0 = max(int(np.searchsorted(x, lo, "left")) - 1, 0)
        i1 = min(int(np.searchsorted(x, hi, "right")) + 1, x.size)
        buckets = max(int(self.ax.bbox.width), 200)
        if i1 - i0 <= 4 * buckets:
            if self._decimated:
                self._line.set_data(x, y)
                self._decimated = False
            return
        edges = np.unique(np.linspace(i0, i1, buckets + 1).astype(int))[:-1]
        seg = y[i0:i1]
        rel = edges - i0
        mins = np.minimum.reduceat(seg, rel)
        maxs = np.maximum.reduceat(seg, rel)
        self._line.set_data(np.repeat(x[edges], 2), np.column_stack([mins, maxs]).ravel())
        self._decimated = True

    def set_cursor_labels(self, x_name, x_unit, y_name, y_unit):
        self._cursor_labels = (x_name, x_unit, y_name, y_unit)

    def _style_axes(self):
        style_plot_axes(self.figure, self.ax)
        for side in ("top", "right"):
            self.ax.spines[side].set_visible(False)
        for side in ("bottom", "left"):
            self.ax.spines[side].set_linewidth(0.7)
        self.ax.tick_params(labelsize=9, length=3, width=0.6, pad=5)
        for label in (self.ax.xaxis.label, self.ax.yaxis.label):
            label.set_fontsize(10)
            label.set_fontfamily(SIZES["font_family"])
        for tick in self.ax.get_xticklabels() + self.ax.get_yticklabels():
            tick.set_fontfamily(SIZES["font_family"])
        self.ax.xaxis.labelpad = 9
        self.ax.yaxis.labelpad = 9
        self.ax.set_axisbelow(True)
        self.ax.grid(True, color=COLORS["border_light"], linewidth=0.6, alpha=0.8)

    def prepare(self, xlabel, ylabel):
        """Clear the previous curve while keeping the app controls in place."""
        self.ax.clear()
        self._line = self._zero = self._message = None
        self.ax.set_xlabel(xlabel)
        self.ax.set_ylabel(ylabel)
        self._style_axes()
        self._decimated = False
        self._relayout()
        self.lbl_cursor.clear()

    def finish(self, x, y, title="", subtitle="", stats="", color=None,
               linewidth=1.2, zero_line=False):
        self._x = np.asarray(x, dtype=float)
        self._y = np.asarray(y, dtype=float)
        self._color = color
        self.header_title.setText(title or "Function")
        self.subtitle.setText(subtitle)
        self.subtitle.setVisible(bool(subtitle))
        self.lbl_stats.setText(stats)
        self._line, = self.ax.plot(
            self._x, self._y, color=self._curve_color(), linewidth=linewidth,
            solid_capstyle="round", solid_joinstyle="round",
        )
        if zero_line:
            self._zero = self.ax.axhline(0, color=COLORS["text_secondary"], linewidth=0.7, alpha=0.65)
        self.ax.margins(x=0.02, y=0.10)
        if self._x.size > 1 and self._x[-1] > self._x[0]:
            self.ax.set_xlim(self._x[0], self._x[-1])
        self._update_view()
        self.nav.mark_home()
        self.btn_fit.setEnabled(bool(self._x.size))
        self.btn_save.setEnabled(bool(self._x.size))
        self.canvas.draw_idle()

    def empty(self, xlabel, ylabel, message="No data loaded"):
        self.prepare(xlabel, ylabel)
        self._x = np.array([])
        self._y = np.array([])
        self._message = self.ax.text(
            0.5, 0.5, message, transform=self.ax.transAxes,
            ha="center", va="center", fontsize=11, color=COLORS["text_secondary"],
        )
        self.subtitle.clear()
        self.subtitle.hide()
        self.lbl_stats.clear()
        self.btn_fit.setEnabled(False)
        self.btn_save.setEnabled(False)
        self.nav.mark_home()
        self.canvas.draw_idle()

    def _curve_color(self):
        if callable(self._color):
            return self._color()
        return self._color or COLORS["accent"]

    def refresh_theme(self):
        """Restyle existing artists, preserving the view, data and edited title."""
        self._style_axes()
        self._relayout()
        if self._line is not None:
            self._line.set_color(self._curve_color())
        if self._zero is not None:
            self._zero.set_color(COLORS["text_secondary"])
        if self._message is not None:
            self._message.set_color(COLORS["text_secondary"])
        self.canvas.draw_idle()

    def _on_mouse_move(self, event):
        if event.inaxes is not self.ax or event.xdata is None or not self._x.size:
            self.lbl_cursor.clear()
            return
        index = int(np.clip(np.searchsorted(self._x, event.xdata), 0, self._x.size - 1))
        if index and abs(self._x[index - 1] - event.xdata) < abs(self._x[index] - event.xdata):
            index -= 1
        x_name, x_unit, y_name, y_unit = self._cursor_labels
        text = (f"{x_name} = {self._x[index]:.4g}{(' ' + x_unit) if x_unit else ''}    "
                f"{y_name} = {self._y[index]:.5g}{(' ' + y_unit) if y_unit else ''}")
        if text != self._last_cursor:
            self._last_cursor = text
            self.lbl_cursor.setText(text)

    def save_image(self):
        title = self.header_title.text()
        filename = "".join(c if c.isalnum() or c in " -_." else "_" for c in title).strip() or "function"
        path, selected_filter = QFileDialog.getSaveFileName(
            self, "Save Function Plot", f"{filename}.png",
            "PNG Image (*.png);;SVG Image (*.svg);;PDF Document (*.pdf)",
        )
        if not path:
            return
        import os
        if not os.path.splitext(path)[1]:
            path += ".svg" if "SVG" in selected_filter else ".pdf" if "PDF" in selected_filter else ".png"
        old_title = self.ax.get_title(loc="left")
        self._relayout()
        try:
            # Include the record name in the exported figure, as the Qt header
            # itself is outside the canvas. Keep the on-screen view unchanged.
            self.ax.set_title(title, fontsize=11, loc="left", pad=14,
                              color=COLORS["text_primary"], fontfamily=SIZES["font_family"])
            self.figure.savefig(path, dpi=200, facecolor=self.figure.get_facecolor())
        except Exception as error:
            QMessageBox.warning(self, "Save Image", f"Could not save the plot:\n{error}")
        finally:
            self.ax.set_title(old_title, loc="left")
            self._relayout()
            self.canvas.draw_idle()

    def dispose(self):
        self._theme_finalizer()

    def closeEvent(self, event):
        self.dispose()
        super().closeEvent(event)