// This walkthrough only annotates the live editor. Navigation never runs an editor action.
(() => {
    "use strict";
    const byId = id => document.getElementById(id);
    const row = id => byId(id).closest(".cb-row");
    const toggle = id => byId(id).closest("label");
    const steps = [
        {
            title: "导入封面底图", targets: [byId("cbDrop")],
            text: "点击或拖入图片。整季共用一张海报就选一张，每集用不同海报可一次选多张。"
        },
        {
            title: "连续生成集号", targets: [row("cbStart"), row("cbCount")],
            text: "开启「叠加集号」。前缀填 EP，起始填 1，数量填 3，补零选 2，就能得到 EP01、EP02、EP03。"
        },
        {
            title: "从文件名取号", targets: [toggle("cbByFilename")],
            text: "多张底图各有集号时，打开这个开关。例如「剧名EP07_1080p」会取到第 7 集。共用一张底图时可跳过。"
        },
        {
            title: "单独修改某一集", targets: [toggle("cbOverrideOn"), byId("cbOverrideGroup")],
            text: "打开「某几集单独改文字」，每行填一条规则。例如输入「3=大结局」，第 3 集就只显示“大结局”。"
        },
        {
            title: "加上剧名", targets: [byId("cbTitle").closest(".cb-card")],
            text: "在「可选标题」输入剧名，调整字号和颜色。用「中心X」左右移动，用「基线Y」上下移动。只要集号时留空即可。"
        },
        {
            title: "选择和保存样式", targets: [byId("cbPresets"), byId("cbUserPresets")],
            text: "点击预设试用不同文字效果。调整好字体、描边和颜色后，点「保存为我的样式」，下次可在这个浏览器里复用。"
        },
        {
            title: "调整集号位置", targets: [row("cbGrid9")],
            text: "用九宫格选对齐位置，再调边距和偏移。也可以直接在预览图上拖动集号，避开人物和剧名。"
        },
        {
            title: "检查整批封面", targets: [row("cbOverview")],
            text: "点「批量总览」查看缩略图，点击任意一张核对底图、集号和标题。也可以填入序号直接跳转。"
        },
        {
            title: "设置导出文件名", targets: [row("cbFnameTpl")],
            text: "文件名可留空，也可填「{name}_{label}」组合底图名与集号文字。后续要配对视频时，可填「EP{n}」保留数字集号。"
        },
        {
            title: "选择格式并导出", targets: [row("cbFormat"), byId("cbExportAll").parentElement],
            text: "选 PNG、JPG、WebP 或分层 PSD。单张点「导出当前」，整批点「全部打包 ZIP」。点「完成」只会关闭引导。"
        }
    ];
    const panel = byId("cbGuide");
    const start = byId("cbGuideStart");
    const prev = byId("cbGuidePrev");
    const next = byId("cbGuideNext");
    const narrow = matchMedia("(max-width: 880px)");
    let active = -1;
    let refresh = 0;

    function place(reveal = false) {
        if (active < 0) return;
        const {width, height} = panel.getBoundingClientRect();
        document.body.style.setProperty("--cb-guide-height", (height + 30) + "px");
        // The form can grow when a toggle expands or when an image is loaded.
        const targets = steps[active].targets.filter(el => el.offsetHeight);
        const rects = targets.map(el => el.getBoundingClientRect());
        const top = Math.min(...rects.map(rect => rect.top));
        const bottom = Math.max(...rects.map(rect => rect.bottom));
        const left = Math.min(...rects.map(rect => rect.left));
        const right = Math.max(...rects.map(rect => rect.right));
        const maxY = innerHeight - height - 12;
        if (narrow.matches) {
            panel.style.left = "12px";
            panel.style.top = maxY + "px";
            if (reveal && (top < 12 || bottom > maxY - 14)) {
                scrollBy(0, top - Math.max(14, (maxY - (bottom - top)) / 2));
            }
            return;
        }
        if (reveal && (top < 10 || bottom > innerHeight - 10)) {
            targets[0].scrollIntoView({block: "center"});
            place();
            return;
        }
        // Prefer the same control column, keeping the canvas unobstructed for dragging.
        const inspector = targets[0].closest(".cb-card");
        let x = left >= width + 28 ? left - width - 16 : right + 16;
        let y = (top + bottom - height) / 2;
        if (inspector && (bottom + 16 <= maxY || top > height + 28)) {
            x = left;
            y = bottom + 16 <= maxY ? bottom + 16 : top - height - 16;
        }
        panel.style.left = Math.max(12, Math.min(x, document.documentElement.clientWidth - width - 12)) + "px";
        panel.style.top = Math.max(12, Math.min(y, maxY)) + "px";
    }

    function schedulePosition() {
        if (active < 0 || refresh) return;
        refresh = requestAnimationFrame(() => {
            refresh = 0;
            place();
        });
    }
    // A new preview can push the file chooser beneath the mobile guide.
    // Re-anchor on layout changes, while respecting deliberate manual scrolling.
    const sizes = new ResizeObserver(() => place(true));
    function show(index) {
        if (active >= 0) steps[active].targets.forEach(el => el.classList.remove("cb-guide-target"));
        if (index >= steps.length) {
            active = -1;
            sizes.disconnect();
            panel.hidden = true;
            start.setAttribute("aria-expanded", "false");
            document.body.classList.remove("cb-guiding");
            document.body.style.removeProperty("--cb-guide-height");
            if (location.hash === "#guide") history.replaceState(null, "", location.href.split("#")[0]);
            start.focus({preventScroll: true});
            return;
        }
        active = index;
        const step = steps[active];
        step.targets.forEach(el => el.classList.add("cb-guide-target"));
        byId("cbGuideCount").textContent = `操作引导  ${active + 1} / ${steps.length}`;
        byId("cbGuideTitle").textContent = step.title;
        byId("cbGuideText").textContent = step.text;
        prev.disabled = active === 0;
        next.textContent = active === steps.length - 1 ? "完成" : "下一步";
        start.setAttribute("aria-expanded", "true");
        panel.hidden = false;
        document.body.classList.add("cb-guiding");
        sizes.observe(panel);
        sizes.observe(document.querySelector(".cb-grid"));
        sizes.observe(document.querySelector(".cb-stage"));
        place(true);
        if (active === 0) next.focus({preventScroll: true});
    }
    start.addEventListener("click", () => show(0));
    prev.addEventListener("click", () => show(active - 1));
    next.addEventListener("click", () => show(active + 1));
    byId("cbGuideExit").addEventListener("click", () => show(steps.length));
    byId("cbGuideLocate").addEventListener("click", () => place(true));
    document.addEventListener("keydown", event => {
        if (event.key === "Escape" && active >= 0) show(steps.length);
    });
    window.addEventListener("resize", () => place(true));
    window.addEventListener("scroll", schedulePosition, {passive: true});
    byId("cbOverrideOn").addEventListener("change", () => {
        if (active >= 0 && steps[active].targets.includes(byId("cbOverrideGroup"))) place(true);
    });
    window.addEventListener("hashchange", () => {
        if (location.hash === "#guide") show(0);
    });
    if (location.hash === "#guide") show(0);
})();
