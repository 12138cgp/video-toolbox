"""Non-modal walkthrough for the toolbox's live Tk controls."""

import tkinter as tk


class GuidedTour:
    """Point out real controls without invoking them or taking a modal grab."""

    def __init__(self, app):
        self.app = app
        self.active = False
        self._timer = None
        self._escape = None
        self._steps = ()

    def start(self, steps, title):
        self.stop()
        self._steps = tuple(steps)
        if not self._steps:
            return
        self._title = title
        self._scale = float(self.app.tk.call("tk", "scaling")) * 72 / 96
        self._build_card()
        # Four narrow frames leave the entire interior of the target interactive.
        self.edges = [tk.Frame(self.app, bg="#0A66C2") for _ in range(4)]
        self._escape = self.app.bind("<Escape>", self._exit_key, add="+")
        self.active = True
        self._show(0)
        self._tick()

    def stop(self):
        if not self.active:
            return
        self.active = False
        if self._timer is not None:
            self.app.after_cancel(self._timer)
            self._timer = None
        self.app.unbind("<Escape>", self._escape)
        self.card.destroy()
        for edge in self.edges:
            edge.destroy()
        self._steps = ()

    def _exit_key(self, _event):
        self.stop()
        return "break"

    def next(self):
        if self.active:
            self._show(self.index + 1)

    def previous(self):
        if self.active and self.index > 0:
            self._show(self.index - 1)

    def _px(self, value):
        return max(1, round(value * self._scale))

    def _build_card(self):
        px = self._px
        normal = ("Microsoft YaHei UI", -px(12))
        self.card = tk.Frame(self.app, bg="white", highlightthickness=px(1),
                             highlightbackground="#0A66C2", padx=px(14), pady=px(11))
        header = tk.Frame(self.card, bg="white")
        header.pack(fill="x")
        self.progress = tk.Label(header, font=normal, fg="#0A66C2", bg="white", anchor="w")
        self.progress.pack(side="left")

        def button(parent, text, command, primary=False):
            return tk.Button(parent, text=text, command=command, cursor="hand2",
                             relief="flat", bd=0, font=normal, padx=px(9), pady=px(4),
                             bg="#0A66C2" if primary else "#EFF4FA",
                             fg="white" if primary else "#26394E",
                             activebackground="#08529B" if primary else "#E0ECF8",
                             activeforeground="white" if primary else "#0A66C2")

        self.exit_button = button(header, "退出引导", self.stop)
        self.exit_button.pack(side="right")
        self.heading = tk.Label(self.card, bg="white", fg="#1F2328", anchor="w",
                                font=("Microsoft YaHei UI", -px(15), "bold"))
        self.heading.pack(fill="x", pady=(px(5), 0))
        self.body = tk.Label(self.card, bg="white", fg="#39485B", font=normal,
                             justify="left", anchor="w")
        self.body.pack(fill="x", pady=(px(4), px(11)))
        footer = tk.Frame(self.card, bg="white")
        footer.pack(fill="x")
        self.locate = button(footer, "重新定位", self._reveal)
        self.advance = button(footer, "下一步", self.next, primary=True)
        self.advance.pack(side="right")
        self.back = button(footer, "上一步", self.previous)
        self.back.pack(side="right", padx=px(6))

    def _show(self, index):
        if index >= len(self._steps):
            self.stop()
            return
        self.index = index
        self.target, title, text = self._steps[index]
        self.progress.config(text=f"{self._title}  ·  {index + 1} / {len(self._steps)}")
        self.heading.config(text=title)
        self.body.config(text=text)
        self.back.config(state="normal" if index else "disabled")
        self.advance.config(text="完成" if index + 1 == len(self._steps) else "下一步")
        self.viewport = self.app
        parent = self.target.master
        while parent is not None and parent != self.app:
            if isinstance(parent, tk.Canvas) and getattr(parent.master, "cv", None) is parent:
                self.viewport = parent
                break
            parent = parent.master
        self._reveal()

    def _reveal(self):
        self.app.update_idletasks()
        target, canvas = self.target, self.viewport
        if not target.winfo_exists():
            self.stop()
            return
        # A freshly switched page can have laid-out children before Windows
        # delivers MapNotify. Use their geometry even during that first frame.
        if canvas != self.app and target.winfo_manager():
            margin = self._px(10)
            x = target.winfo_rootx() - canvas.winfo_rootx()
            y = target.winfo_rooty() - canvas.winfo_rooty()
            if x < margin or x + target.winfo_width() > canvas.winfo_width() - margin:
                canvas.xview_moveto((canvas.canvasx(0) + x - margin) / canvas.master.body.winfo_width())
            below = canvas.winfo_height() - y - target.winfo_height()
            if y < margin or below < margin or max(y, below) < self.card.winfo_reqheight() + 2 * margin:
                canvas.yview_moveto((canvas.canvasy(0) + y - margin) / canvas.master.body.winfo_height())
            self.app.update_idletasks()
        self._geometry = None
        self._position()

    def _bounds(self, widget):
        x = widget.winfo_rootx() - self.app.winfo_rootx()
        y = widget.winfo_rooty() - self.app.winfo_rooty()
        return x, y, x + widget.winfo_width(), y + widget.winfo_height()

    def _position(self):
        if not self.target.winfo_exists():
            self.stop()
            return
        if not self.app.winfo_viewable():
            self._geometry = None
            return
        width, height = self.app.winfo_width(), self.app.winfo_height()
        geometry = (width, height, self._bounds(self.viewport), self._bounds(self.target),
                    self.target.winfo_ismapped())
        if geometry == self._geometry:
            return
        self._geometry = geometry
        _, _, (vx, vy, vr, vb), (x, y, r, b), mapped = geometry
        left, top, right, bottom = max(x, vx), max(y, vy), min(r, vr), min(b, vb)
        visible = mapped and left < right and top < bottom
        if visible:
            self.locate.pack_forget()
            border, inset = self._px(2), self._px(3)
            x0, y0 = left - inset, top - inset
            w, h = right - left + 2 * inset, bottom - top + 2 * inset
            rectangles = [(x0, y0, w, border), (x0, y0 + h - border, w, border),
                          (x0, y0, border, h), (x0 + w - border, y0, border, h)]
            for edge, (ex, ey, ew, eh) in zip(self.edges, rectangles):
                edge.place(x=ex, y=ey, width=ew, height=eh)
                edge.lift()
        else:
            for edge in self.edges:
                edge.place_forget()
            if mapped:
                self.locate.pack(side="left")
            else:
                self.locate.pack_forget()

        gap = self._px(12)
        cw = min(width - 2 * gap, self._px(350))
        self.body.config(wraplength=max(1, cw - self._px(36)))
        self.app.update_idletasks()
        ch = self.card.winfo_reqheight()
        max_x, max_y = width - cw - gap, height - ch - gap
        cx = max(gap, min(max_x, (left + right - cw) // 2))
        cy = max(gap, min(max_y, (top + bottom - ch) // 2))
        # Clip against the actual canvas, not the full scrollable page.
        choices = [(cx, bottom + gap), (cx, top - gap - ch),
                   (right + gap, cy), (left - gap - cw, cy)]
        position = next(((x, y) for x, y in choices
                         if visible and gap <= x <= max_x and gap <= y <= max_y), None)
        if position is None:
            position = (max_x, gap if top > height - bottom else max_y)
        self.card.place(x=position[0], y=position[1], width=cw)
        self.card.lift()

    def _tick(self):
        self._timer = None
        if self.active:
            self._position()
        if self.active:
            self._timer = self.app.after(75, self._tick)
