# MediaPipe Tasks Vision 0.10.14 (vendored)

From npm `@mediapipe/tasks-vision@0.10.14` (Apache License 2.0, Google LLC), so the
phone-camera face check works without internet (Android app, or the Pi with no uplink).

- `vision_bundle.mjs`: the JavaScript API (FaceLandmarker, FilesetResolver)
- `wasm/vision_wasm_internal.{js,wasm}`: the SIMD runtime (all current phones).
  Phones without WebAssembly SIMD load the non-SIMD runtime from the CDN instead.

The model is `../../models/face_landmarker.task`: MediaPipe's Face Landmarker (float16 v1),
the same file the Pi uses (`Raspberry/models/face_landmarker.task`, SHA-256 64184e22…).
