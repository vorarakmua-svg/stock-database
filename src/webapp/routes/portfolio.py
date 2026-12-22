"""The portfolio page (``/portfolio``) and its data (``GET /api/portfolio``), over ``webapp.portfolio``."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from ..dependencies import get_reader
from ..portfolio import compare_holdings
from ..repository import Reader
from .pages import templates

router = APIRouter()

MAX_HOLDINGS = 200


@router.get("/portfolio", response_class=HTMLResponse)
def portfolio_page(request: Request) -> Any:
    """The page is the same for everyone: static/portfolio.js fills it with the holdings this browser keeps."""
    return templates.TemplateResponse(request, "portfolio.html", {"request": request})


@router.get("/api/portfolio", tags=["portfolio"])
def portfolio(tickers: str, r: Reader = Depends(get_reader)) -> Dict[str, Any]:
    """The comma-separated *tickers*, each beside better-placed companies of its group. One the database lacks is
    kept, ``known`` false, so that its weight still counts."""
    wanted = list(dict.fromkeys(t.strip().upper() for t in tickers.split(",") if t.strip()))
    if len(wanted) > MAX_HOLDINGS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_HOLDINGS} tickers")
    return {"holdings": compare_holdings(r, wanted)}
