// /scan-test: the three commercial SDKs (d-f). Each loads only when /api/scan-test/config says its key is set;
// the key arrives from the server at start and is never stored or logged here. Pinned versions; APIs taken from each
// package's published type definitions (.d.ts) of exactly these versions. Not yet run with a real key.
// Interface: start({ el, key, resolution, onLoaded, onCamera, onRead(text, format) }) -> async stop()
(function () {
  const SCANDIT_CORE = "https://cdn.jsdelivr.net/npm/@scandit/web-datacapture-core@8.7.2/build/js/umd/index.js";
  const SCANDIT_BARCODE = "https://cdn.jsdelivr.net/npm/@scandit/web-datacapture-barcode@8.7.2/build/js/umd/index.js";
  const SCANDIT_LIB = "https://cdn.jsdelivr.net/npm/@scandit/web-datacapture-barcode@8.7.2/sdc-lib/";
  const STRICH_ESM = "https://cdn.jsdelivr.net/npm/@pixelverse/strichjs-sdk@1.18.1/dist/strich.js";
  const DYNAMSOFT = "https://cdn.jsdelivr.net/npm/dynamsoft-barcode-reader-bundle@11.6.5000/dist/dbr.bundle.js";

  function loadScript(url) {
    return new Promise((resolve, reject) => {
      if (document.querySelector(`script[data-src="${url}"]`)) return resolve();
      const s = document.createElement("script");
      s.src = url;
      s.dataset.src = url;
      s.crossOrigin = "anonymous";
      s.onload = () => resolve();
      s.onerror = () => reject(new Error(`could not load ${url} (no internet?)`));
      document.head.appendChild(s);
    });
  }

  // ------------------------------------------------------------ d) Scandit (UMD globals SDCCore, SDCBarcode)
  let scanditContext = null;   // one DataCaptureContext per page (the SDK keeps a shared instance)
  async function scandit({ el, key, resolution, onLoaded, onCamera, onRead }) {
    await loadScript(SCANDIT_CORE);
    await loadScript(SCANDIT_BARCODE);   // needs SDCCore first
    const C = window.SDCCore, B = window.SDCBarcode;
    if (!scanditContext) {
      scanditContext = await C.DataCaptureContext.forLicenseKey(key, {
        libraryLocation: SCANDIT_LIB, moduleLoaders: [B.barcodeCaptureLoader()] });
    }
    const ctx = scanditContext;
    onLoaded();
    const s = new B.BarcodeCaptureSettings();
    s.enableSymbologies([B.Symbology.QR, B.Symbology.Code128, B.Symbology.EAN13UPCA, B.Symbology.Code39]);
    const counts = [...Array(37)].map((_, i) => i + 4);   // 4..40 symbols: short location codes (default starts at 6)
    s.settingsForSymbology(B.Symbology.Code39).activeSymbolCounts = counts;
    s.settingsForSymbology(B.Symbology.Code128).activeSymbolCounts = counts;
    s.codeDuplicateFilter = 800;
    s.locationSelection = C.RectangularLocationSelection.withWidthAndAspectRatio(
      new C.NumberWithUnit(0.8, C.MeasureUnit.Fraction), 0.5);
    const capture = await B.BarcodeCapture.forContext(ctx, s);
    capture.addListener({
      didScan: (_mode, session) => {
        const b = session.newlyRecognizedBarcode;
        if (!b) return;
        const gs1 = b.symbology === B.Symbology.Code128 && b.isGS1DataCarrier;
        onRead(b.data, gs1 ? "GS1-128" : new B.SymbologyDescription(b.symbology).readableName);
      },
    });
    const camera = C.Camera.pickBestGuess();   // back camera
    const cs = B.BarcodeCapture.recommendedCameraSettings;
    cs.preferredResolution = resolution === "1920x1080" ? C.VideoResolution.FullHD : C.VideoResolution.HD;
    await camera.applySettings(cs);
    await ctx.setFrameSource(camera);
    const view = await C.DataCaptureView.forContext(ctx);
    view.connectToElement(el);
    const overlay = await B.BarcodeCaptureOverlay.withBarcodeCaptureForView(capture, view);
    await overlay.setViewfinder(new C.RectangularViewfinder(C.RectangularViewfinderStyle.Square));
    await camera.switchToDesiredState(C.FrameSourceState.On);
    onCamera();
    return async () => {
      await capture.setEnabled(false);
      await camera.switchToDesiredState(C.FrameSourceState.Off);
      await ctx.setFrameSource(null);
      view.detachFromElement();
      await ctx.removeAllModes();
    };
  }

  // ------------------------------------------------------------ e) STRICH (ES module; WASM is inside the JS)
  async function strich({ el, key, resolution, onLoaded, onCamera, onRead }) {
    const { StrichSDK, BarcodeReader } = await import(STRICH_ESM);
    await StrichSDK.initialize(key);
    onLoaded();
    const reader = new BarcodeReader({
      selector: el,
      engine: { symbologies: ["qr", "code128", "upca", "ean13", "code39"], duplicateInterval: 800 },
      locator: { regionOfInterest: { left: 0.1, right: 0.1, top: 0.25, bottom: 0.25 } },
      frameSource: { resolution: resolution === "1920x1080" ? "full-hd" : "hd" },
    });
    reader.detected = (detections) => {
      for (const d of detections) {
        const gs1 = d.typeName === "code128" && d.symbologyIdentifier === "]C1";
        onRead(d.data, gs1 ? "GS1-128" : d.typeName);
      }
    };
    await reader.initialize();
    await reader.start();
    onCamera();
    return async () => { await reader.stop(); await reader.destroy(); };   // destroy releases the camera
  }

  // ------------------------------------------------------------ f) Dynamsoft (UMD global Dynamsoft)
  async function dynamsoft({ el, key, resolution, onLoaded, onCamera, onRead }) {
    await loadScript(DYNAMSOFT);
    const D = window.Dynamsoft, F = D.DBR.EnumBarcodeFormat;
    D.License.LicenseManager.initLicense(key);
    D.Core.CoreModule.loadWasm();
    const router = await D.CVR.CaptureVisionRouter.createInstance();
    const view = await D.DCE.CameraView.createInstance();
    const cam = await D.DCE.CameraEnhancer.createInstance(view);
    el.append(view.getUIElement());
    router.setInput(cam);
    const st = await router.getSimplifiedSettings("ReadSingleBarcode");
    st.barcodeSettings.barcodeFormatIds = F.BF_QR_CODE | F.BF_CODE_128 | F.BF_UPC_A | F.BF_EAN_13 | F.BF_CODE_39;
    await router.updateSettings("ReadSingleBarcode", st);
    onLoaded();
    await router.addResultReceiver({
      onDecodedBarcodesReceived: (r) => { for (const it of r.barcodeResultItems) onRead(it.text, it.formatString); },
    });
    const filter = new D.Utility.MultiFrameResultCrossFilter();
    filter.enableResultCrossVerification("barcode", true);
    filter.enableResultDeduplication("barcode", true);
    await router.addResultFilter(filter);
    cam.setScanRegion({ x: 10, y: 25, width: 80, height: 50, isMeasuredInPercentage: true });
    const [w, h] = resolution.split("x").map(Number);
    await cam.setResolution({ width: w, height: h });
    await cam.open();   // back camera by default
    await router.startCapturing("ReadSingleBarcode");
    onCamera();
    return async () => { router.stopCapturing(); await cam.close(); cam.dispose(); router.dispose(); };
  }

  window.SDK_READERS = { scandit: { start: scandit }, strich: { start: strich }, dynamsoft: { start: dynamsoft } };
})();
