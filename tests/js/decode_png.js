// Decodes PNG files with the vendored zxing-wasm (app/static/vendor), the same reader and formats as scanner.js.
// Usage: node tests/js/decode_png.js <png> [<png> ...]  ->  one JSON line per file: {text, format} or {}
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const vendor = path.join(__dirname, "..", "..", "app", "static", "vendor", "zxing-wasm-3.1.8");
const sc = require("../../app/static/scanner.js");
const ctx = { console, URL, TextDecoder, TextEncoder, WebAssembly, setTimeout, Uint8Array };
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(vendor, "zxing_reader.iife.js"), "utf8") + "\n;globalThis.ZXingWASM = ZXingWASM;", ctx);
const Z = ctx.ZXingWASM;
const wasm = fs.readFileSync(path.join(vendor, "zxing_reader.wasm"));

(async () => {
  await Z.prepareZXingModule({
    overrides: { wasmBinary: wasm.buffer.slice(wasm.byteOffset, wasm.byteOffset + wasm.byteLength) },
    fireImmediately: true,
  });
  for (const file of process.argv.slice(2)) {
    const res = await Z.readBarcodes(new Uint8Array(fs.readFileSync(file)),
                                     { formats: ["QRCode", "Code128", "UPCA", "EAN13", "Code39"], tryHarder: true });
    const r = res.find(x => x.isValid);
    console.log(JSON.stringify(r ? { text: r.text, format: sc.formatName(r.format, r.symbologyIdentifier) } : {}));
  }
})().catch(e => { console.error(e); process.exit(1); });
