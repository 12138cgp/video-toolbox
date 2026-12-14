/* One layout/paint path for preview, raster exports and layered PSD.
   The stable digit reference is shared with the CodeBuddy alignment fix. */
async function renderTo(canvas, c, idx, bg, keepLayers = false) {
    if (!bg?.img) throw new Error("请先导入背景图");
    const W = bg.w, H = bg.h;
    if (!Number.isInteger(W) || !Number.isInteger(H) || W < 1 || H < 1 || W * H > 32000000 || Math.max(W, H) > 16384) {
        throw new Error("图片尺寸超出本地处理范围：最长边 16384 像素、总像素 3200 万以内");
    }
    const px = H * c.sizePct / 100, reference = c.prefix + "0123456789" + c.suffix
        + (c.numStyle === "cn" ? "零一二三四五六七八九十百千" : c.numStyle === "roman" ? "IVXLCDM" : "");
    if (c.numberOn !== false) await ensureFont(c.font, px, reference + labelFor(c, idx, bg));
    if (c.title) await ensureFont(c.font, H * c.titleSizePct / 100, c.title);
    canvas.width = W; canvas.height = H;
    const composite = canvas.getContext("2d"), layers = [];
    function style(ctx) {
        ctx.font = fontString(c.font, px);
        ctx.textBaseline = "alphabetic";
        ctx.lineJoin = "round"; ctx.miterLimit = 2;
        if ("letterSpacing" in ctx) ctx.letterSpacing = px * c.tracking / 100 + "px";
        else if (c.tracking) throw new Error("当前浏览器不支持画布字距，请更新浏览器或将字距设为 0");
    }
    // Paint one temporary layer at a time. Only PSD keeps the pixel layers in memory.
    function paint(name, draw, blendMode = "normal") {
        const surface = document.createElement("canvas"); surface.width = W; surface.height = H;
        const ctx = surface.getContext("2d"); style(ctx); draw(ctx);
        composite.save(); composite.globalCompositeOperation = blendMode === "screen" ? "screen" : "source-over";
        composite.drawImage(surface, 0, 0); composite.restore();
        if (keepLayers) layers.push({name, canvas: surface, blendMode});
        else { surface.width = 0; surface.height = 0; }
    }
    paint("底图（平面原图）", ctx => ctx.drawImage(bg.img, 0, 0, W, H));
    if (c.numberOn !== false) {
        const ctx = document.createElement("canvas").getContext("2d"); style(ctx);
        const margin = Math.min(W, H) * c.marginPct / 100;
        const align = c.anchor[1] === "l" ? "left" : c.anchor[1] === "c" ? "center" : "right";
        const x = (align === "left" ? margin : align === "center" ? W / 2 : W - margin) + W * c.nudgeXPct / 100;
        ctx.textAlign = align;
        const ref = ctx.measureText(reference);
        const ascent = Number.isFinite(ref.actualBoundingBoxAscent) ? ref.actualBoundingBoxAscent : px * .72;
        const descent = Number.isFinite(ref.actualBoundingBoxDescent) ? ref.actualBoundingBoxDescent : px * .2;
        const y = (c.anchor[0] === "t" ? margin + ascent : c.anchor[0] === "m" ? H / 2 + (ascent - descent) / 2 : H - margin - descent) + H * c.nudgeYPct / 100;
        const text = labelFor(c, idx, bg), textW = ctx.measureText(text).width;
        const left = align === "left" ? x : align === "center" ? x - textW / 2 : x - textW;
        const top = y - ascent, bottom = y + descent;
        if (c.scrimOn) paint("装饰 · 序号遮罩", ctx => {
            const scx = left + textW / 2, scy = (top + bottom) / 2;
            const rx = textW / 2 + px * c.scrimSpread / 100;
            const ry = (bottom - top) / 2 + px * c.scrimSpread / 100;
            const RR = Math.max(rx, ry, 1);
            ctx.translate(scx, scy);
            ctx.scale(rx / RR, ry / RR);
            const a = Math.max(0, Math.min(1, c.scrimAlpha / 100));
            const g = ctx.createRadialGradient(0, 0, 0, 0, 0, RR);
            g.addColorStop(0, hexA(c.scrimColor, a));
            g.addColorStop(0.55, hexA(c.scrimColor, a * 0.72));
            g.addColorStop(1, hexA(c.scrimColor, 0));
            ctx.fillStyle = g;
            ctx.beginPath(); ctx.arc(0, 0, RR, 0, Math.PI * 2); ctx.fill();
        });
        if (c.plateOn) paint("装饰 · 文字底板", ctx => {
            const pad = px * c.platePad / 100;
            ctx.globalAlpha = Math.max(0, Math.min(1, c.plateAlpha / 100)); ctx.fillStyle = c.plateColor;
            roundRectPath(ctx, left - pad, top - pad, textW + pad * 2, ascent + descent + pad * 2, px * c.plateRadius / 100);
            ctx.fill();
        });
        if (c.glowOn) paint("装饰 · 集号辉光", ctx => {
            ctx.textAlign = align; ctx.globalCompositeOperation = "lighter";
            ctx.fillStyle = c.glowColor; ctx.shadowColor = c.glowColor; ctx.shadowBlur = px * c.glowSpreadPct / 100;
            for (let g = 0; g < c.glowStrength; g++) ctx.fillText(text, x, y);
        }, "screen");
        paint("集号 · " + text + "（像素文字）", ctx => {
            ctx.textAlign = align;
            const strokes = [];
            if (c.stroke2On && c.stroke2Pct > 0) strokes.push({width: c.stroke2Pct, color: c.stroke2Color});
            if (c.strokeOn && c.strokePct > 0) strokes.push({width: c.strokePct, color: c.strokeColor});
            [...strokes, null].forEach((stroke, i) => {
                ctx.shadowColor = i === 0 && c.shadowOn ? c.shadowColor : "transparent";
                ctx.shadowBlur = i === 0 && c.shadowOn ? px * c.shadowBlurPct / 100 : 0;
                ctx.shadowOffsetX = i === 0 && c.shadowOn ? px * c.shadowXPct / 100 : 0;
                ctx.shadowOffsetY = i === 0 && c.shadowOn ? px * c.shadowYPct / 100 : 0;
                if (stroke) {
                    ctx.lineWidth = px * stroke.width / 100; ctx.strokeStyle = stroke.color; ctx.strokeText(text, x, y);
                } else {
                    if (c.gradOn) {
                        const gradient = c.gradDir === "h" ? ctx.createLinearGradient(left, 0, left + textW, 0) : ctx.createLinearGradient(0, top, 0, bottom);
                        gradient.addColorStop(0, c.color); gradient.addColorStop(1, c.gradColor); ctx.fillStyle = gradient;
                    } else ctx.fillStyle = c.color;
                    ctx.fillText(text, x, y);
                }
            });
        });
    }
    if (c.title) paint("标题 · " + c.title + "（像素文字）", ctx => {
        ctx.font = fontString(c.font, H * c.titleSizePct / 100);
        if ("letterSpacing" in ctx) ctx.letterSpacing = "0px";
        ctx.textAlign = "center"; ctx.fillStyle = c.titleColor;
        ctx.fillText(c.title, W * c.titleXPct / 100, H * c.titleYPct / 100);
    });
    return {width: W, height: H, canvas, layers};
}
