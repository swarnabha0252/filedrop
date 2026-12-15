import hmac
import time
from urllib.parse import quote
from collections import deque
from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.session import get_session
from app.services.file_service import FileService, FileValidationError, FileSizeError, FileTypeError
from app.core.security import verify_password
from app.schemas.file import (
    FileUploadResponse,
    FileMetadataResponse,
    FileDownloadVerifyRequest,
    FileDownloadVerifyResponse,
    FileDeleteRequest,
    ErrorResponse,
    ErrorDetail,
)
from app.core.config import settings

router = APIRouter(prefix="/api/v1/files", tags=["files"])


def get_file_service() -> FileService:
    return FileService()


upload_times = {}


def limit_uploads(request: Request):
    now = time.monotonic()
    cutoff = now - settings.RATE_LIMIT_WINDOW_SECONDS
    for host, times in list(upload_times.items()):
        if times[-1] <= cutoff:
            del upload_times[host]
    host = request.client.host if request.client else "unknown"
    times = upload_times.setdefault(host, deque())
    while times and times[0] <= cutoff:
        times.popleft()
    if len(times) >= settings.RATE_LIMIT_REQUESTS:
        raise HTTPException(429, "Too many uploads. Try again later.")
    times.append(now)


def download_ticket(record, deadline: int) -> str:
    message = f"{record.token}:{deadline}".encode()
    signature = hmac.digest(record.password_hash.encode(), message, "sha256").hex()
    return f"{deadline}.{signature}"


def valid_ticket(record, ticket: str) -> bool:
    try:
        deadline = int(ticket.split(".", 1)[0])
    except ValueError:
        return False
    return deadline >= time.time() and hmac.compare_digest(
        ticket.encode(), download_ticket(record, deadline).encode()
    )


@router.post("", response_model=FileUploadResponse, status_code=201)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    expiry: int = Form(...),
    password: Optional[str] = Form(None),
    download_limit: Optional[int] = Form(None),
    session: AsyncSession = Depends(get_session),
    file_service: FileService = Depends(get_file_service),
):
    limit_uploads(request)
    if not 0 < expiry <= 2147483647:
        raise HTTPException(
            status_code=400,
            detail=ErrorResponse(error=ErrorDetail(code="INVALID_EXPIRY", message="Expiry must be between 1 and 2147483647 seconds")).model_dump(),
        )

    if download_limit is not None and not 1 <= download_limit <= 2147483647:
        raise HTTPException(
            status_code=400,
            detail=ErrorResponse(error=ErrorDetail(code="INVALID_DOWNLOAD_LIMIT", message="Download limit must be between 1 and 2147483647")).model_dump(),
        )

    try:
        file_record = await file_service.upload_file(
            session=session,
            file=file.file,
            filename=file.filename or "unnamed",
            content_type=file.content_type or "application/octet-stream",
            expiry_seconds=expiry,
            password=password,
            download_limit=download_limit,
        )
    except FileSizeError as e:
        raise HTTPException(
            status_code=413,
            detail=ErrorResponse(error=ErrorDetail(code="FILE_TOO_LARGE", message=str(e))).model_dump(),
        )
    except FileTypeError as e:
        raise HTTPException(
            status_code=415,
            detail=ErrorResponse(error=ErrorDetail(code="UNSUPPORTED_FILE_TYPE", message=str(e))).model_dump(),
        )
    except FileValidationError as e:
        raise HTTPException(
            status_code=400,
            detail=ErrorResponse(error=ErrorDetail(code="INVALID_FILE", message=str(e))).model_dump(),
        )

    base_url = settings.FRONTEND_URL.rstrip("/")
    download_url = (
        f"{base_url}/f/{file_record.token}" if file_record.password_hash
        else str(request.url_for("download_file", token=file_record.token))
    )

    return FileUploadResponse(
        token=file_record.token,
        download_url=download_url,
        delete_token=file_record.delete_token,
        expires_at=file_record.expires_at,
        filename=file_record.filename,
        size=file_record.size,
        download_limit=file_record.download_limit,
    )


async def available_file(session, file_service, token):
    file_record = await file_service.get_file_by_token(session, token)
    
    if not file_record:
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse(error=ErrorDetail(code="FILE_NOT_FOUND", message="File not found")).model_dump(),
        )

    if file_record.status != "active" or file_record.expires_at < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=410,
            detail=ErrorResponse(error=ErrorDetail(code="FILE_EXPIRED", message="This file has expired")).model_dump(),
        )

    if file_record.download_limit is not None and file_record.download_count >= file_record.download_limit:
        raise HTTPException(
            status_code=410,
            detail=ErrorResponse(error=ErrorDetail(code="DOWNLOAD_LIMIT_REACHED", message="Download limit reached")).model_dump(),
        )

    return file_record


@router.get("/{token}", response_model=FileMetadataResponse)
async def get_file_metadata(
    token: str,
    session: AsyncSession = Depends(get_session),
    file_service: FileService = Depends(get_file_service),
):
    file_record = await available_file(session, file_service, token)

    return FileMetadataResponse(
        filename=file_record.filename,
        size=file_record.size,
        mime_type=file_record.mime_type,
        expires_at=file_record.expires_at,
        download_count=file_record.download_count,
        download_limit=file_record.download_limit,
        password_required=file_record.password_hash is not None,
    )


@router.post("/{token}/verify", response_model=FileDownloadVerifyResponse)
async def verify_password_for_download(
    token: str,
    request: FileDownloadVerifyRequest,
    http_request: Request,
    session: AsyncSession = Depends(get_session),
    file_service: FileService = Depends(get_file_service),
):
    file_record = await available_file(session, file_service, token)

    if file_record.password_hash is None:
        raise HTTPException(
            status_code=400,
            detail=ErrorResponse(error=ErrorDetail(code="NO_PASSWORD_REQUIRED", message="This file does not require a password")).model_dump(),
        )

    if not verify_password(request.password, file_record.password_hash):
        raise HTTPException(
            status_code=401,
            detail=ErrorResponse(error=ErrorDetail(code="INVALID_PASSWORD", message="Incorrect password")).model_dump(),
        )

    ticket = download_ticket(file_record, int(time.time()) + 60)
    download_url = http_request.url_for("download_file", token=token).include_query_params(ticket=ticket)

    return FileDownloadVerifyResponse(authorized=True, download_url=str(download_url))


@router.get("/{token}/download")
async def download_file(
    token: str,
    request: Request,
    ticket: str = "",
    session: AsyncSession = Depends(get_session),
    file_service: FileService = Depends(get_file_service),
):
    try:
        return await stream_download(token, ticket, session, file_service)
    except HTTPException as exc:
        if "text/html" not in request.headers.get("accept", "") or exc.status_code not in (401, 404, 410):
            raise
        frontend = settings.FRONTEND_URL.rstrip("/")
        return RedirectResponse(
            f"{frontend}/f/{quote(token, safe='')}",
            headers={"Vary": "Accept", "Cache-Control": "no-store"},
        )


async def stream_download(token, ticket, session, file_service):
    file_record = await available_file(session, file_service, token)

    if file_record.password_hash and not valid_ticket(file_record, ticket):
        raise HTTPException(
            status_code=401,
            detail=ErrorResponse(error=ErrorDetail(code="PASSWORD_REQUIRED", message="Password required")).model_dump(),
        )

    file_stream = await file_service.storage.download(file_record.storage_key)
    if not file_stream:
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse(error=ErrorDetail(code="FILE_MISSING", message="File not found in storage")).model_dump(),
        )

    try:
        if not await file_service.increment_download_count(session, file_record):
            raise HTTPException(410, "This link has expired or reached its download limit.")
    except BaseException:
        file_stream.close()
        raise

    def iter_file():
        try:
            chunk_size = 8192
            while True:
                chunk = file_stream.read(chunk_size)
                if not chunk:
                    break
                yield chunk
        finally:
            file_stream.close()

    encoded = quote(file_record.filename, safe="")
    disposition = (
        f'attachment; filename="{encoded}"' if encoded == file_record.filename
        else f"attachment; filename*=UTF-8''{encoded}"
    )
    headers = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": disposition,
        "Content-Type": file_record.mime_type,
        "Content-Length": str(file_record.size),
    }

    return StreamingResponse(iter_file(), headers=headers, media_type=file_record.mime_type)


@router.delete("/{token}")
async def delete_file(
    token: str,
    request: FileDeleteRequest,
    session: AsyncSession = Depends(get_session),
    file_service: FileService = Depends(get_file_service),
):
    success = await file_service.delete_file(session, token, request.delete_token)
    
    if not success:
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse(error=ErrorDetail(code="FILE_NOT_FOUND", message="File not found or invalid delete token")).model_dump(),
        )

    return {"message": "File deleted successfully"}