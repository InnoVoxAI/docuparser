"""Compara modelos de visão do OpenRouter no OCR, com o prompt de produção.

Motivo (AR-89): em hml e prod, `OPENROUTER_MODEL` e `OPENROUTER_FALLBACK_MODEL` são
o mesmo `qwen/qwen2.5-vl-72b-instruct`, que no OpenRouter tem um único provedor
(Parasail). Quando ele limita (429 "rate-limited upstream"), o fallback de modelo
não tem para onde ir. Este script mede candidatos a fallback (ou a primário) nos
mesmos documentos.

Cada página de cada arquivo vai para cada modelo por `_call_openrouter` (mesmo
prompt, `max_tokens`, parse de JSON e remoção de loop do código de produção). PDF
é renderizado a 300 DPI como no engine.

ATENÇÃO: gasta créditos do OpenRouter com a OPENROUTER_API_KEY do ambiente. Use
`--dry-run` para ver quantas chamadas seriam feitas sem chamar a API.

Uso (de docuparse-project/backend-ocr, com o run_script.sh para injetar o .env):

    /docuparser/run_script.sh .venv/bin/python scripts/compare_ocr_models.py \\
        --models qwen/qwen2.5-vl-72b-instruct google/gemini-2.5-flash \\
                 anthropic/claude-haiku-5.5 qwen/qwen3-vl-235b-a22b-instruct \\
        --max-pages 3 \\
        /caminho/escaneado.pdf /caminho/manuscrito.jpg /caminho/recibo.jpg

Saída em `--out` (padrão: /tmp/ocr-model-comparison/<timestamp>):
    summary.md               tabela por modelo e por arquivo/página
    results.csv              uma linha por chamada
    <arquivo>/<modelo>/page_N.txt   texto extraído, para comparar lado a lado
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

BACKEND_OCR_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_OCR_ROOT))

import cv2  # noqa: E402
import fitz  # noqa: E402
import numpy as np  # noqa: E402
from infrastructure.engines import openrouter_engine  # noqa: E402

DEFAULT_MODELS = [
    "qwen/qwen2.5-vl-72b-instruct",  # atual (primário e fallback em hml/prod)
    "google/gemini-2.5-flash",
    "anthropic/claude-haiku-5.5",
    "qwen/qwen3-vl-235b-a22b-instruct",
]
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}


@dataclass
class CallResult:
    file: str
    page: str
    model: str
    elapsed_s: float
    chars: int
    parse_error: bool
    truncated: bool
    confidence: Any
    handwritten: Any
    error: str


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)


def _load_pages(path: Path, max_pages: int) -> list[tuple[str, Any]]:
    """Páginas como imagens BGR, do mesmo jeito que o engine as gera."""
    data = path.read_bytes()
    if path.suffix.lower() == ".pdf" or data[:4] == b"%PDF":
        pages: list[tuple[str, Any]] = []
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            zoom = 300 / 72
            for index, page in enumerate(doc, start=1):
                if index > max_pages:
                    break
                pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                    pix.height, pix.width, pix.n
                )
                if pix.n == 1:
                    img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
                else:
                    img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
                pages.append((f"page_{index}", img))
        finally:
            doc.close()
        return pages
    if path.suffix.lower() in IMAGE_SUFFIXES:
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError(f"não consegui decodificar a imagem {path}")
        return [("image_1", img)]
    raise ValueError(f"tipo de arquivo não suportado: {path}")


def _call(model: str, img: Any, label: str, timeout_s: int) -> tuple[dict, float, str]:
    start = time.monotonic()
    try:
        result = openrouter_engine._call_openrouter(
            img, page_label=label, timeout_s=timeout_s, model_override=model
        )
        return result, time.monotonic() - start, ""
    except Exception as exc:  # noqa: BLE001 — queremos registrar qualquer falha
        return {}, time.monotonic() - start, f"{type(exc).__name__}: {exc}"[:300]


def _summary_markdown(results: list[CallResult], models: list[str]) -> str:
    lines = [
        "# Comparação de modelos de OCR",
        "",
        f"Gerado em {datetime.now().isoformat(timespec='seconds')}.",
        "",
        "## Por modelo",
        "",
        "| Modelo | Chamadas | Erros | parse_error | Truncadas | Tempo médio (s) | Tempo máx (s) | Caracteres (total) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for model in models:
        rows = [r for r in results if r.model == model]
        if not rows:
            continue
        ok = [r for r in rows if not r.error]
        avg = sum(r.elapsed_s for r in ok) / len(ok) if ok else 0
        mx = max((r.elapsed_s for r in ok), default=0)
        lines.append(
            f"| `{model}` | {len(rows)} | {sum(1 for r in rows if r.error)} | "
            f"{sum(1 for r in rows if r.parse_error)} | {sum(1 for r in rows if r.truncated)} | "
            f"{avg:.1f} | {mx:.1f} | {sum(r.chars for r in rows)} |"
        )
    lines += [
        "",
        "## Por página",
        "",
        "| Arquivo | Página | Modelo | s | Chars | Conf. | Manuscrito | Flags |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        flags = ", ".join(
            f
            for f, on in (
                ("ERRO: " + r.error, bool(r.error)),
                ("parse_error", r.parse_error),
                ("truncada", r.truncated),
            )
            if on
        )
        lines.append(
            f"| {r.file} | {r.page} | `{r.model}` | {r.elapsed_s:.1f} | {r.chars} | "
            f"{r.confidence if r.confidence is not None else ''} | "
            f"{r.handwritten if r.handwritten is not None else ''} | {flags} |"
        )
    lines += [
        "",
        "Compare os textos em `<arquivo>/<modelo>/page_N.txt`: acentos, números,",
        "valores e datas pesam mais que o total de caracteres.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="+", type=Path, help="PDFs ou imagens")
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    parser.add_argument(
        "--max-pages", type=int, default=3, help="páginas por PDF (padrão 3)"
    )
    parser.add_argument("--timeout", type=int, default=120, help="timeout HTTP (s)")
    parser.add_argument(
        "--with-retry",
        action="store_true",
        help="mantém o retry do AR-89 (padrão: 1 tentativa, para medir o modelo cru)",
    )
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument(
        "--dry-run", action="store_true", help="só conta as chamadas, sem API"
    )
    args = parser.parse_args()

    pages_by_file: list[tuple[Path, list[tuple[str, Any]]]] = []
    for path in args.files:
        if not path.exists():
            print(f"arquivo não encontrado: {path}", file=sys.stderr)
            return 2
        pages_by_file.append((path, _load_pages(path, args.max_pages)))

    total_pages = sum(len(p) for _, p in pages_by_file)
    total_calls = total_pages * len(args.models)
    print(
        f"{len(pages_by_file)} arquivo(s), {total_pages} página(s), "
        f"{len(args.models)} modelo(s) → {total_calls} chamada(s) ao OpenRouter"
    )
    for path, pages in pages_by_file:
        print(f"  {path.name}: {', '.join(label for label, _ in pages)}")
    if args.dry_run:
        return 0
    if not os.getenv("OPENROUTER_API_KEY", "").strip():
        print(
            "OPENROUTER_API_KEY não definida (rode pelo run_script.sh)", file=sys.stderr
        )
        return 2
    if not args.with_retry:
        os.environ["OPENROUTER_RETRY_MAX_ATTEMPTS"] = "1"

    out = args.out or Path("/tmp/ocr-model-comparison") / datetime.now().strftime(
        "%Y%m%d-%H%M%S"
    )
    out.mkdir(parents=True, exist_ok=True)

    results: list[CallResult] = []
    done = 0
    for path, pages in pages_by_file:
        for label, img in pages:
            for model in args.models:
                done += 1
                parsed, elapsed, error = _call(model, img, label, args.timeout)
                text = "" if error else openrouter_engine._extract_ocr_text(parsed)
                result = CallResult(
                    file=path.name,
                    page=label,
                    model=model,
                    elapsed_s=round(elapsed, 2),
                    chars=len(text),
                    parse_error=bool(parsed.get("parse_error")),
                    truncated=bool(parsed.get("_truncated")),
                    confidence=parsed.get("confidence_0_1"),
                    handwritten=parsed.get("with_handwritten_text"),
                    error=error,
                )
                results.append(result)
                text_dir = out / _safe(path.name) / _safe(model)
                text_dir.mkdir(parents=True, exist_ok=True)
                (text_dir / f"{label}.txt").write_text(
                    text or (f"[ERRO] {error}" if error else ""), encoding="utf-8"
                )
                print(
                    f"[{done}/{total_calls}] {path.name} {label} {model}: "
                    f"{elapsed:.1f}s {len(text)} chars"
                    + (f" ERRO {error[:80]}" if error else "")
                    + (" parse_error" if result.parse_error else "")
                    + (" truncada" if result.truncated else "")
                )

    with (out / "results.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(asdict(results[0]).keys()))
        writer.writeheader()
        writer.writerows(asdict(r) for r in results)
    (out / "summary.md").write_text(
        _summary_markdown(results, args.models), encoding="utf-8"
    )
    print(f"\nResultados em {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
