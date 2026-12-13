"""Recorte de página em faixas para o OCR por imagem (boletos Banese e CREA-PE).

Com a página inteira numa chamada só, o modelo de visão pula blocos: no boleto
do CREA-PE a coluna da esquerda (CNPJ, endereço e CEP do beneficiário) sumia, e
um boleto pequeno no meio de uma página de manual (Banese) perde detalhe. Lida
em faixas horizontais, cada região recebe atenção própria e a resposta de cada
chamada fica mais curta (menos chance de laço ou truncamento). O custo em tokens
é o mesmo: os tokens de imagem acompanham os pixels, e as faixas somam a página.

Passos:
  1. recorta a página para a caixa do conteúdo (tira margem em branco);
  2. corta em faixas no meio da maior faixa em branco perto de cada corte ideal,
     para não partir linha de texto;
  3. amplia a região estreita (boleto pequeno embutido) até `MIN_REGION_WIDTH`.
"""

from __future__ import annotations

import math

import cv2
import numpy as np

# Páginas mais baixas que isso vão inteiras (foto pequena, recibo, testes).
MIN_SPLIT_HEIGHT = 1000
# Faixa com altura até 0,75 × largura: A4 em retrato a 300 DPI dá 2 faixas.
MAX_BAND_ASPECT = 0.75
MAX_BANDS = 4
# Região mais estreita que isso é ampliada (até MAX_UPSCALE ×).
MIN_REGION_WIDTH = 1600
MAX_UPSCALE = 2.5
# Abaixo disso a imagem é pequena demais para recortar ou ampliar com proveito.
MIN_REGION_SIDE = 200


def _ink_mask(image_bgr: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    # Fundo acinzentado de scanner: o limiar acompanha a média da página.
    threshold = min(200.0, float(gray.mean()) - 30.0)
    return gray < threshold


def _content_bbox(mask: np.ndarray) -> tuple[int, int, int, int]:
    """Caixa (y0, y1, x0, x1) do conteúdo, com margem; a imagem toda se vazia."""
    height, width = mask.shape
    rows = np.flatnonzero(mask.sum(axis=1) >= max(2, int(width * 0.002)))
    cols = np.flatnonzero(mask.sum(axis=0) >= max(2, int(height * 0.002)))
    if rows.size == 0 or cols.size == 0:
        return 0, height, 0, width
    margin_y = max(4, int(height * 0.01))
    margin_x = max(4, int(width * 0.01))
    return (
        max(0, int(rows[0]) - margin_y),
        min(height, int(rows[-1]) + 1 + margin_y),
        max(0, int(cols[0]) - margin_x),
        min(width, int(cols[-1]) + 1 + margin_x),
    )


def _cut_rows(mask: np.ndarray, bands: int) -> list[int]:
    """Linhas de corte: em cada janela, o centro do trecho com menos tinta.

    A tinta por linha é suavizada numa janela vertical, então o mínimo cai no
    meio de um espaço em branco largo (entre blocos), não no vão estreito entre
    o rótulo e o valor de uma célula.
    """
    height = mask.shape[0]
    row_ink = mask.sum(axis=1).astype(np.float64)
    smooth = max(3, int(height * 0.004)) * 2 + 1
    profile = np.convolve(row_ink, np.ones(smooth), mode="same")
    band_height = height / bands
    half_window = band_height * 0.35
    cuts: list[int] = []
    for k in range(1, bands):
        target = k * band_height
        lo = max(cuts[-1] + 1 if cuts else 1, int(target - half_window))
        hi = min(height - 1, int(target + half_window))
        if hi <= lo:
            cuts.append(int(target))
            continue
        cuts.append(lo + int(np.argmin(profile[lo:hi])))
    return cuts


def _upscale_if_narrow(region: np.ndarray) -> np.ndarray:
    height, width = region.shape[:2]
    if width >= MIN_REGION_WIDTH or min(height, width) < MIN_REGION_SIDE:
        return region
    scale = min(MAX_UPSCALE, MIN_REGION_WIDTH / width)
    return cv2.resize(
        region,
        (round(width * scale), round(height * scale)),
        interpolation=cv2.INTER_CUBIC,
    )


def default_band_count(image_bgr: np.ndarray) -> int:
    """Faixas da primeira leitura: 1 para imagem baixa ou larga."""
    height, width = image_bgr.shape[:2]
    if height < MIN_SPLIT_HEIGHT or width == 0:
        return 1
    return max(1, min(MAX_BANDS, math.ceil(height / (width * MAX_BAND_ASPECT))))


def split_into_regions(image_bgr: np.ndarray, bands: int | None = None) -> list[np.ndarray]:
    """Recorta a página e devolve as faixas, de cima para baixo.

    `bands=None` usa `default_band_count`. Imagem menor que `MIN_REGION_SIDE`
    volta intacta, numa lista de um item.
    """
    height, width = image_bgr.shape[:2]
    if min(height, width) < MIN_REGION_SIDE:
        return [image_bgr]

    mask = _ink_mask(image_bgr)
    y0, y1, x0, x1 = _content_bbox(mask)
    crop = image_bgr[y0:y1, x0:x1]
    crop_mask = mask[y0:y1, x0:x1]

    count = default_band_count(image_bgr) if bands is None else bands
    count = max(1, min(MAX_BANDS, count, crop.shape[0] // MIN_REGION_SIDE or 1))
    if count == 1:
        return [_upscale_if_narrow(crop)]

    edges = [0, *_cut_rows(crop_mask, count), crop.shape[0]]
    return [
        _upscale_if_narrow(crop[top:bottom])
        for top, bottom in zip(edges, edges[1:])
        if bottom > top
    ]
