/* cover-export.js — 封面导出编码模块（PNG/JPEG/WEBP/PSD）。普通 script 引用，无 DOM UI、无上传、无本地持久化。 */
(function () {
  'use strict';

  var PSD_MIME = 'image/vnd.adobe.photoshop';
  var PSD_SCRIPT = 'vendor/js/ag-psd.min.js';
  var RASTER = { png: 'image/png', jpeg: 'image/jpeg', webp: 'image/webp' };
  var psdLibPromise = null;

  function fail(msg) { throw new Error(msg); }

  function checkFormat(format) {
    if (format !== 'png' && format !== 'jpeg' && format !== 'webp' && format !== 'psd') {
      fail('不支持的导出格式：' + format + '（仅支持 png、jpeg、webp、psd）');
    }
  }

  function checkScene(scene) {
    if (!scene || !scene.canvas) fail('导出失败：缺少最终合成画布（scene.canvas）');
    if (!Number.isInteger(scene.width) || !Number.isInteger(scene.height) || scene.width < 1 || scene.height < 1 || scene.canvas.width !== scene.width || scene.canvas.height !== scene.height) fail('导出失败：画布尺寸无效或与合成画布不符');
  }

  function toBlob(canvas, mime, quality) {
    return new Promise(function (resolve) {
      canvas.toBlob(function (b) { resolve(b); }, mime, quality);
    });
  }

  async function rasterBlob(canvas, mime, quality) {
    var blob = await toBlob(canvas, mime, quality);
    if (!blob) fail('导出失败：浏览器未能生成图像数据（可能不支持该格式）');
    if (blob.type !== mime) fail('导出失败：生成文件的类型（' + blob.type + '）与目标格式不符，已中止以保证扩展名真实');
    return blob;
  }

  function clampQuality(q) {
    var n = q == null || q === '' ? 0.95 : Number(q);
    if (!isFinite(n)) n = 0.95;
    return Math.min(1, Math.max(0.1, n));
  }

  function loadPsdLib() {
    if (window.CoverPsd && window.CoverPsd.writePsd) return Promise.resolve(window.CoverPsd);
    if (!psdLibPromise) {
      psdLibPromise = new Promise(function (resolve, reject) {
        var s = document.createElement('script');
        s.src = PSD_SCRIPT;
        var timer = setTimeout(function () { failed('PSD 导出库加载超时，请重试'); }, 15000);
        function failed(message) { clearTimeout(timer); s.remove(); reject(new Error(message)); }
        s.onload = function () {
          clearTimeout(timer);
          if (window.CoverPsd && window.CoverPsd.writePsd) resolve(window.CoverPsd);
          else failed('PSD 导出库异常，请重试');
        };
        s.onerror = function () {
          failed('PSD 导出库加载失败，请重试');
        };
        document.head.appendChild(s);
      });
      psdLibPromise.catch(function () { psdLibPromise = null; }); // 失败即清空缓存，允许下次重试
    }
    return psdLibPromise;
  }

  async function encodePsd(scene) {
    if (scene.width * scene.height > 16000000 || scene.width > 30000 || scene.height > 30000) {
      fail('导出失败：PSD 尺寸超限（总像素不得超过 16,000,000，宽高不得超过 30,000 像素），请缩小画布或改用 PNG/WEBP');
    }
    if (!Array.isArray(scene.layers) || !scene.layers.length || scene.layers.some(l => !l.canvas)) fail('导出失败：缺少图层像素');
    var lib = await loadPsdLib();
    var doc = {
      width: scene.width,
      height: scene.height,
      canvas: scene.canvas, // 合成预览
      children: (scene.layers || []).map(function (l) {
        return { left: 0, top: 0, canvas: l.canvas, name: l.name, blendMode: l.blendMode || 'normal' };
      })
    };
    var buffer = lib.writePsd(doc); // 由成熟库负责二进制协议，保留透明，不启用 Background 压平
    return new Blob([buffer], { type: PSD_MIME });
  }

  async function encodeJpeg(scene, options) {
    var matte = document.createElement('canvas');
    matte.width = scene.width;
    matte.height = scene.height;
    var ctx = matte.getContext('2d');
    ctx.fillStyle = options.matte || '#ffffff';
    ctx.fillRect(0, 0, scene.width, scene.height);
    ctx.drawImage(scene.canvas, 0, 0);
    return rasterBlob(matte, 'image/jpeg', clampQuality(options.quality));
  }

  async function encode(scene, format, options) {
    options = options || {};
    checkFormat(format);
    checkScene(scene);
    if (format === 'psd') return encodePsd(scene);
    if (format === 'jpeg') return encodeJpeg(scene, options);
    return rasterBlob(scene.canvas, RASTER[format], format === 'webp' ? clampQuality(options.quality) : undefined);
  }

  function extension(format) {
    checkFormat(format);
    return format === 'jpeg' ? 'jpg' : format;
  }

  function description(format) {
    checkFormat(format);
    switch (format) {
      case 'png': return 'PNG：无损，保留透明通道。';
      case 'jpeg': return 'JPEG：不透明，先按底色铺底再合成（默认白色，可用 matte 自定义），可用 quality 控制画质。';
      case 'webp': return 'WEBP：有损压缩但保留透明通道，体积更小，可用 quality 控制画质。';
      case 'psd': return 'PSD：保留可分层移动的像素图层（层名标注如「集号（像素文字）」）；文字已栅格化为像素，不能在 Photoshop 中直接改字；压平的底图内部不会还原。';
    }
  }

  window.CoverExport = { encode: encode, extension: extension, description: description };
})();
