# Third-party dependencies

AgentScribe uses the pinned WhisperLiveKit pipeline. Source pins are maintained in requirements-runtime.txt; binary distributions retain their own exact dependency manifests and notices.

- psutil 7.2.2: https://github.com/giampaolo/psutil — BSD-3-Clause. Desktop-only CPU/RAM process-tree sampling on Windows and macOS; upstream wheel retains its license. Model runtimes do not require it.
- WhisperLiveKit: https://github.com/QuentinFuxa/WhisperLiveKit
  - Commit: 94a2ac6f1b7a4a54b9dd1218039ee09bc78ccb7e
  - Apache-2.0. Its own distribution retains upstream research implementation notices.
- Qwen3-ASR-causal package: https://github.com/QuentinFuxa/Qwen3-ASR-causal
  - Commit: 89752586ca978d72773732422b81bf03eea2e5e2
  - Apache-2.0. LinguaFlow selects its windowed backend, not the English-only causal checkpoint.
- Qwen3-ASR: https://github.com/QwenLM/Qwen3-ASR — Apache-2.0.
- NLLB weights: https://huggingface.co/facebook/nllb-200-distilled-600M — CC-BY-NC-4.0.
- Hy-MT2-1.8B weights: https://huggingface.co/tencent/Hy-MT2-1.8B — Apache-2.0. Downloaded separately; source releases do not include weights.
- Hy-MT2-1.8B-GGUF: https://huggingface.co/tencent/Hy-MT2-1.8B-GGUF — Apache-2.0; the Metal installer downloads the pinned official Q4_K_M weights and upstream license separately.
- llama.cpp: https://github.com/ggml-org/llama.cpp — MIT; the separate runtime installer downloads pinned b11254 platform archives and verifies SHA-256; source releases do not bundle them.
- nagisa/DyNet remain installed dependencies; the Windows Unicode-path compatibility layer copies the installed package temporarily without changing its implementation or license files.

No model weights are distributed in this repository. Dependency and model licenses remain separate from application code. Upstream benchmark figures do not constitute LinguaFlow performance measurements.

## macOS system audio

- PyObjC 11.1: https://github.com/ronaldoussoren/pyobjc — MIT. The macOS desktop distribution includes the core bridge and Cocoa/CoreMedia/ScreenCaptureKit/libdispatch bindings; Windows and the inference environments do not install them. The Cocoa wheel retains the upstream full MIT copyright and license in its distribution metadata. ScreenCaptureKit is an operating-system framework; no virtual audio driver is bundled.

## Contextual segmentation

- wtpsplit 2.2.1 / SaT: https://github.com/segment-any-text/wtpsplit
- SaT-3l-sm model: https://huggingface.co/segment-any-text/sat-3l-sm ; tokenizer: https://huggingface.co/facebookAI/xlm-roberta-base . Downloads use pinned revisions in `semantic_model.py`; upstream license and model-card terms apply. Only the segmentation ONNX weights and tokenizer are downloaded, not XLM-R language-model weights.

## Audio processing and historical experiments

- The DeepFilterNet experiment and its dedicated dependencies/model were removed on 2026-10-05; it is not a current runtime component. Historical provenance: https://github.com/Rikorose/DeepFilterNet . Existing experiment evidence remains archived.
- ONNX / ONNX Runtime: https://github.com/onnx/onnx and https://github.com/microsoft/onnxruntime — Apache-2.0 / MIT.

## Optional course material processing

The `knowledge` extra installs SDK/parser/credential libraries into the desktop environment; no new model weights are bundled. Installed metadata checked on 2026-10-08 identifies:

- DeepSeek Harness and Cordis: https://github.com/deepseek-ai/deepseek-harness — the Electron desktop payload includes the JavaScript agent loop and its selected services for course questions, conversations and post-class note review. The build pins the components in `desktop/dsh/package-lock.json` and ships the bundled package inventory and license texts in `desktop/dist/dsh-licenses/`.
- The course trajectory viewer uses the official DSH 0.2.2-rc.5 React view, event projection and UI primitives under MIT. Its browser dependencies are pinned in `desktop/package-lock.json`. Both desktop packages include their production dependency license files under the Electron payload's `Licenses/` directory. The KaTeX fonts carry the SIL Open Font License 1.1, reproduced with the fonts' copyright notices in `Licenses/katex/KaTeX-fonts-OFL.txt`.
- langchain-deepseek, langchain-openai and langchain-core: https://github.com/langchain-ai/langchain — MIT.
- pypdf 6.19.0: https://github.com/py-pdf/pypdf — BSD-3-Clause.
- keyring 25.7.0: https://github.com/jaraco/keyring — MIT.
- Transitive OpenAI SDK 3.26.0 uses Apache-2.0; Pydantic 2.13.5 and LangSmith 0.14.4 use MIT. They are SDK dependencies; their presence does not enable OpenAI model calls or LangSmith tracing.

Upstream distributions retain their license files. The optional group's root versions are pinned in `pyproject.toml`; this is not a complete transitive lockfile. Supplier service terms and API charges are separate from code licenses. Only explicitly allowed course text and page images are sent to DeepSeek; raw audio remains local.

Full-page PDF/Office rendering separately installs `@deepseek-ai/libreoffice-kit@0.1.3` from https://github.com/deepseek-ai/dsh-libreoffice-kit — MPL-2.0, with matching platform engine dependencies. `scripts/install_documents.py` retains upstream license/notice files and the engine distributions' supplied source material under the managed component path selected by `runtime_paths.document_renderer()` (including the legacy `.runtime/document-renderer` layout); the binaries and dependencies are not committed or bundled in source releases. PDFium, LibreOffice and other engine dependencies retain their own licenses/notices. Application adapter code imports the installed component without modifying its covered files. Future binary redistribution must preserve the applicable notices and source availability requirements.

The DSH application at https://github.com/deepseek-ai/deepseek-harness is MIT, but its license does not replace the independent rendering component's MPL-2.0 or engine licenses. This integration does not copy or install the full DSH harness.

`knowledge/render_web.py` adapts the relative-resource admission, finite asset packing, strict text decoding and static image normalization rules from DSH 0.2.0-rc.2: `packages/client/ui-sidebar-documentpreview/src/client/html/{pack,read-relative,bytes}.ts` and `packages/attachment/attachment-local`. The installed DSH distribution was inspected read-only. Python and the existing Electron runtime replace React/sharp/attachment-store implementations; CSS/static module dependencies, owned offline screenshots and AgentScribe provenance are application adaptations. The existing Electron runtime supplies Chromium rendering and image codecs; Electron/Chromium notices ship with that runtime. Marked 18.1.2 (MIT), with no transitive runtime dependencies, supplies Markdown parsing. No DSH runtime, Cordis framework, attachment database or extra Python imaging/browser engine is added.

The upstream MIT notice is retained for these adaptations:

```text
MIT License

Copyright (c) 2026 DeepSeek

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

Three small public legacy Office regression fixtures are adapted from Apache POI under Apache-2.0. Their fixed source revision, SHA-256, attribution and full license are retained in `tests/fixtures/course_formats/NOTICE.md` and `LICENSE.txt`; no private course materials are included.

## Native application updates

- Sparkle 2.10.0: https://github.com/sparkle-project/Sparkle — BSD-style license; official framework includes its helpers. Mac builds retain the upstream LICENSE in `Licenses/Sparkle-LICENSE.txt`.
- WinSparkle 0.9.4: https://github.com/vslavik/winsparkle — MIT; Windows installer assembly retains the upstream COPYING in `Licenses/WinSparkle.txt`.
- Inno Setup: https://jrsoftware.org/isinfo.php — Windows installer compiler used on the build machine, not a desktop runtime dependency.
- cryptography 50.0.2: https://github.com/pyca/cryptography — Apache-2.0 OR BSD-3-Clause; release/development dependency for independently verifying Ed25519 installer signatures. Bundled dependencies are recorded in each platform's desktop.lock.


## Electron 候选前端（源码开发依赖）

`desktop/package-lock.json` 固定新增前端依赖：Electron、React、React DOM、Radix UI、Vite 使用 MIT；TypeScript 与 Playwright 使用 Apache-2.0。其完整许可保留于各安装包；Chromium、Node.js 等 Electron 随附组件另有第三方许可。正式安装包包含 Electron 的 LICENSE 与 LICENSES.chromium.html 等完整声明，以及 Marked 的 MIT 许可，不以本摘要替代分发许可。PySide6/Qt 仅属于可选旧界面开发对照，不进入正式载荷。

Electron 双前端包会附带 Electron 发行归档内的 LICENSE / LICENSES.chromium.html，以及锁定的 React、Radix 和生产依赖许可全文。`react-remove-scroll-bar` 2.3.8 的 npm 包遗漏 LICENSE，补充文本来自[上游许可](https://github.com/theKashey/react-remove-scroll-bar/blob/master/LICENSE)，保存在 `packaging/electron/react-remove-scroll-bar-LICENSE`，摘要随源码清单封存。Electron 两平台归档的固定 SHA-256 来自版本 45.0.0 的官方 SHASUMS256.txt，见 `packaging/electron/assets.json`。
