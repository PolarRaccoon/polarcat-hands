from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from PIL import Image, UnidentifiedImageError

from .config import SERVICE_VERSION, Settings
from .operator import _complete_order, _safe_order_summary
from .store import InvalidTransition, OrderRecord, OrderStore


DEFAULT_MAX_UPLOAD_MIB = 15
MUTATION_HEADER = "X-PolarCat-Operator"
MUTATION_VALUE = "1"
ORDER_ID_RE = re.compile(r"^ord_[0-9a-f]{32}$")
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}


OPERATOR_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
  <meta name="color-scheme" content="dark light">
  <title>PolarCat Operator</title>
  <style>
    :root{font-family:system-ui,-apple-system,sans-serif;color:#eef2ff;background:#11131a}
    *{box-sizing:border-box}body{margin:0;min-height:100vh;background:linear-gradient(160deg,#171a25,#0d0f15)}
    main{width:min(760px,100%);margin:auto;padding:20px 14px 70px}header{display:flex;align-items:center;justify-content:space-between;gap:12px}
    h1{font-size:1.55rem;margin:0}.sub{color:#a8afc2;margin:5px 0 18px}.status{min-height:24px;color:#fbbf24}
    button,.pick{border:0;border-radius:12px;padding:12px 15px;font:inherit;font-weight:700;cursor:pointer;background:#3b82f6;color:white;text-align:center}
    button.secondary,.pick.secondary{background:#2a3040;color:#eef2ff}button.danger{background:#dc2626}button:disabled{opacity:.45;cursor:not-allowed}
    .orders{display:grid;gap:14px}.card{background:#1c202c;border:1px solid #343a4c;border-radius:17px;padding:16px;box-shadow:0 10px 25px #0004}
    .top{display:flex;justify-content:space-between;gap:10px;align-items:start}.badge{padding:4px 9px;border-radius:999px;background:#293247;color:#93c5fd;font-size:.82rem}
    .id{font:600 .82rem ui-monospace,monospace;color:#a8afc2;overflow-wrap:anywhere}.marker{font:800 1.2rem ui-monospace,monospace;letter-spacing:.04em;margin:14px 0 4px;color:#f8fafc;overflow-wrap:anywhere}
    .meta{color:#a8afc2;font-size:.9rem;margin:4px 0}.actions{display:flex;flex-wrap:wrap;gap:9px;margin-top:14px}.upload{display:none;margin-top:15px;padding-top:15px;border-top:1px solid #343a4c}
    .upload.active{display:block}.file-input{position:absolute;left:-9999px}.preview{display:none;width:100%;max-height:390px;object-fit:contain;background:#0a0b10;border-radius:12px;margin:12px 0}.preview.active{display:block}
    .empty{padding:36px 18px;text-align:center;color:#a8afc2;background:#1c202c;border:1px dashed #3a4052;border-radius:17px}
    .foot{margin-top:22px;color:#777f92;font-size:.82rem}.success{color:#4ade80}.error{color:#f87171}
    @media (prefers-color-scheme:light){:root{color:#172033;background:#eef2f7}body{background:#eef2f7}.card,.empty{background:white;border-color:#d8deea}.sub,.meta,.id{color:#586176}.marker{color:#172033}.badge{background:#e1edff;color:#174a91}button.secondary,.pick.secondary{background:#e1e7f0;color:#172033}}
  </style>
</head>
<body>
<main>
  <header><div><h1>PolarCat Operator</h1><div class="sub">LAN control · one evidence photo per order</div></div><button class="secondary" id="refresh">Refresh</button></header>
  <div class="status" id="status" role="status" aria-live="polite"></div>
  <section class="orders" id="orders"></section>
  <div class="foot">Evidence stays private after completion. Publishing a proof or photograph is always a separate operator action.</div>
</main>
<script>
const ordersNode=document.querySelector('#orders');
const statusNode=document.querySelector('#status');
let preferred=decodeURIComponent(location.hash.slice(1));
let maxUploadBytes=15*1024*1024;
function message(text,kind=''){statusNode.textContent=text;statusNode.className='status '+kind}
async function api(path,options={}){
  options.cache='no-store';
  const response=await fetch(path,options);
  let body={};try{body=await response.json()}catch(_error){}
  if(!response.ok)throw new Error(body.detail||body.error||`Request failed (${response.status})`);
  return body;
}
function el(tag,className,text){const node=document.createElement(tag);if(className)node.className=className;if(text!==undefined)node.textContent=text;return node}
function button(text,className,handler){const node=el('button',className,text);node.type='button';node.addEventListener('click',handler);return node}
function chooseFile(input){input.value='';input.click()}
async function copyText(value){try{await navigator.clipboard.writeText(value)}catch(_error){const area=document.createElement('textarea');area.value=value;area.style.position='fixed';area.style.opacity='0';document.body.append(area);area.select();document.execCommand('copy');area.remove()}}
function renderOrder(order){
  const card=el('article','card');card.id=order.order_id;
  const top=el('div','top');const left=el('div');left.append(el('div','id',order.order_id),el('div','marker',order.marker_nonce));
  top.append(left,el('span','badge',order.status.replace('_',' ')));card.append(top);
  card.append(el('div','meta',`Paid ${order.amount} USDC · ${order.network_label}`),el('div','meta',`Updated ${new Date(order.updated_at).toLocaleString()}`));
  const actions=el('div','actions');
  actions.append(button('Copy marker','secondary',async()=>{await copyText(order.marker_nonce);message('Marker copied.','success')}));
  if(order.status==='queued')actions.append(button('Start task','',async event=>{event.currentTarget.disabled=true;try{await api(`/api/orders/${encodeURIComponent(order.order_id)}/start`,{method:'POST',headers:{'X-PolarCat-Operator':'1'}});message('Task marked in progress.','success');await load()}catch(error){message(error.message,'error');event.currentTarget.disabled=false}}));
  if(order.status==='queued'||order.status==='in_progress'){
    const upload=el('div','upload');
    const camera=document.createElement('input');camera.type='file';camera.accept='image/jpeg,image/png,image/webp';camera.setAttribute('capture','environment');camera.className='file-input';
    const gallery=document.createElement('input');gallery.type='file';gallery.accept='image/jpeg,image/png,image/webp';gallery.className='file-input';
    const preview=document.createElement('img');preview.className='preview';preview.alt='Evidence preview';
    const complete=button('Complete with this photo','danger',async()=>{});complete.disabled=true;
    let selected=null;let previewUrl=null;
    function selectedFile(file){if(file.size>maxUploadBytes){selected=null;complete.disabled=true;message(`Photo exceeds the ${(maxUploadBytes/1048576).toFixed(0)} MiB limit.`,'error');return}selected=file;if(previewUrl)URL.revokeObjectURL(previewUrl);previewUrl=URL.createObjectURL(file);preview.src=previewUrl;preview.classList.add('active');complete.disabled=false;message(`${file.name||'Photo'} selected (${(file.size/1048576).toFixed(1)} MiB).`)}
    camera.addEventListener('change',()=>{if(camera.files[0])selectedFile(camera.files[0])});gallery.addEventListener('change',()=>{if(gallery.files[0])selectedFile(gallery.files[0])});
    complete.addEventListener('click',async()=>{if(!selected)return;if(!confirm(`Complete ${order.order_id} with this photo?`))return;complete.disabled=true;message('Uploading and signing evidence…');try{await api(`/api/orders/${encodeURIComponent(order.order_id)}/complete`,{method:'POST',headers:{'Content-Type':selected.type||'image/jpeg','X-PolarCat-Operator':'1'},body:selected});message('Order completed and signed. Evidence remains private.','success');location.hash='';preferred='';await load()}catch(error){message(error.message,'error');complete.disabled=false}});
    const pickers=el('div','actions');pickers.append(button('Take photo','',()=>chooseFile(camera)),button('Choose from gallery','secondary',()=>chooseFile(gallery)));
    upload.append(pickers,camera,gallery,preview,complete);actions.append(button('Add evidence','secondary',()=>upload.classList.toggle('active')));card.append(actions,upload);
  }else{card.append(actions);if(order.evidence_sha256)card.append(el('div','meta',`Evidence: ${order.evidence_sha256}`))}
  return card;
}
async function load(){message('Loading orders…');try{const data=await api('/api/orders');maxUploadBytes=data.max_upload_bytes;ordersNode.replaceChildren();if(!data.orders.length)ordersNode.append(el('div','empty','No paid orders yet.'));else data.orders.forEach(order=>ordersNode.append(renderOrder(order)));message(`${data.orders.length} order${data.orders.length===1?'':'s'} shown.`);if(preferred){const target=document.getElementById(preferred);if(target){target.scrollIntoView({behavior:'smooth',block:'start'});target.style.outline='2px solid #3b82f6'}}}catch(error){message(error.message,'error')}}
document.querySelector('#refresh').addEventListener('click',load);load();
</script>
</body>
</html>
"""


def _operator_document(order: OrderRecord) -> dict[str, Any]:
    summary = _safe_order_summary(order)
    evidence: dict[str, Any] = {}
    if order.evidence_json:
        parsed = json.loads(order.evidence_json)
        if isinstance(parsed, dict):
            evidence = parsed
    return {
        "order_id": summary["order_id"],
        "offer_id": summary["offer_id"],
        "status": summary["status"],
        "marker_nonce": summary["marker_nonce"],
        "created_at": summary["created_at"],
        "updated_at": summary["updated_at"],
        "amount": "1.00",
        "network": order.payment_network,
        "network_label": (
            "Base Sepolia" if order.payment_network == "eip155:84532" else "Base"
        ),
        "transaction": order.transaction_id,
        "evidence_sha256": evidence.get("sha256"),
    }


def _configured_password() -> str:
    password = os.getenv("POLARCAT_OPERATOR_PASSWORD", "")
    if len(password) < 24 or len(password) > 256:
        raise ValueError(
            "POLARCAT_OPERATOR_PASSWORD must contain between 24 and 256 characters"
        )
    return password


def _configured_upload_limit() -> int:
    value = int(os.getenv("POLARCAT_OPERATOR_MAX_UPLOAD_MIB", str(DEFAULT_MAX_UPLOAD_MIB)))
    if not 1 <= value <= 50:
        raise ValueError("POLARCAT_OPERATOR_MAX_UPLOAD_MIB must be between 1 and 50")
    return value * 1024 * 1024


def _validate_order_id(order_id: str) -> None:
    if not ORDER_ID_RE.fullmatch(order_id):
        raise HTTPException(status_code=404, detail="order not found")


def create_operator_app(
    application: Settings | None = None,
    *,
    password: str | None = None,
    max_upload_bytes: int | None = None,
) -> FastAPI:
    settings = application or Settings.from_env()
    expected_password = password if password is not None else _configured_password()
    if len(expected_password) < 24:
        raise ValueError("operator password must contain at least 24 characters")
    upload_limit = (
        max_upload_bytes if max_upload_bytes is not None else _configured_upload_limit()
    )
    if upload_limit < 1:
        raise ValueError("operator upload limit must be positive")
    store = OrderStore(settings.db_path, settings.evidence_dir)
    store.initialize()
    security = HTTPBasic(auto_error=False)

    app = FastAPI(
        title="PolarCat Hands LAN Operator",
        version=SERVICE_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.order_store = store
    app.state.max_upload_bytes = upload_limit

    def require_operator(
        credentials: HTTPBasicCredentials | None = Depends(security),
    ) -> None:
        supplied_user = credentials.username if credentials else ""
        supplied_password = credentials.password if credentials else ""
        expected_digest = hashlib.sha256(expected_password.encode("utf-8")).digest()
        supplied_digest = hashlib.sha256(supplied_password.encode("utf-8")).digest()
        valid = secrets.compare_digest(supplied_user.encode("utf-8"), b"operator")
        valid = valid and secrets.compare_digest(supplied_digest, expected_digest)
        if not valid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="operator authentication required",
                headers={"WWW-Authenticate": 'Basic realm="PolarCat Operator", charset="UTF-8"'},
            )

    def require_mutation(request: Request) -> None:
        if request.headers.get(MUTATION_HEADER) != MUTATION_VALUE:
            raise HTTPException(status_code=403, detail="operator mutation header required")

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "img-src 'self' blob:; connect-src 'self'; form-action 'self'; "
            "frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        return response

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def operator_page(_: None = Depends(require_operator)) -> HTMLResponse:
        return HTMLResponse(OPERATOR_HTML)

    @app.get("/api/orders", include_in_schema=False)
    async def list_orders(_: None = Depends(require_operator)) -> dict[str, Any]:
        orders = list(reversed(store.list_orders()))
        active = [order for order in orders if order.status in {"queued", "in_progress"}]
        completed = [order for order in orders if order.status == "completed"][:10]
        return {
            "version": SERVICE_VERSION,
            "max_upload_bytes": upload_limit,
            "orders": [_operator_document(order) for order in [*active, *completed]],
        }

    @app.post("/api/orders/{order_id}/start", include_in_schema=False)
    async def start_order(
        order_id: str,
        request: Request,
        _: None = Depends(require_operator),
    ) -> dict[str, Any]:
        require_mutation(request)
        _validate_order_id(order_id)
        try:
            return _operator_document(store.start_order(order_id))
        except KeyError as error:
            raise HTTPException(status_code=404, detail="order not found") from error
        except InvalidTransition as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/orders/{order_id}/complete", include_in_schema=False)
    async def complete_order(
        order_id: str,
        request: Request,
        _: None = Depends(require_operator),
    ) -> dict[str, Any]:
        require_mutation(request)
        _validate_order_id(order_id)
        content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
        if content_type not in ALLOWED_IMAGE_TYPES:
            raise HTTPException(
                status_code=415,
                detail="upload must be JPEG, PNG, or WebP",
            )

        content_length = request.headers.get("content-length")
        if content_length:
            try:
                declared_size = int(content_length)
            except ValueError as error:
                raise HTTPException(status_code=400, detail="invalid content length") from error
            if declared_size > upload_limit:
                raise HTTPException(status_code=413, detail="photo exceeds upload limit")

        incoming_dir = settings.data_dir / "incoming"
        incoming_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(incoming_dir, 0o700)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{order_id}-", suffix=".upload", dir=incoming_dir
        )
        temporary_path = Path(temporary_name)
        received = 0
        try:
            with os.fdopen(descriptor, "wb") as target:
                os.chmod(temporary_path, 0o600)
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > upload_limit:
                        raise HTTPException(status_code=413, detail="photo exceeds upload limit")
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
            if received == 0:
                raise HTTPException(status_code=400, detail="empty photo upload")
            completed = _complete_order(settings, store, order_id, temporary_path, None)
            return _operator_document(completed)
        except HTTPException:
            raise
        except KeyError as error:
            raise HTTPException(status_code=404, detail="order not found") from error
        except InvalidTransition as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except (UnidentifiedImageError, Image.DecompressionBombError, ValueError) as error:
            raise HTTPException(status_code=422, detail=f"invalid or unsafe image: {error}") from error
        finally:
            temporary_path.unlink(missing_ok=True)

    return app
