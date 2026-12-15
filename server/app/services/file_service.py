import os
import re
from datetime import datetime, timedelta, timezone
from typing import BinaryIO, Optional
from sqlalchemy import select, update, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError
from app.models.file import File, FileStatus
from app.services.storage_service import StorageService, get_storage_service
from app.services.token_service import generate_public_token, generate_private_delete_token
from app.core.security import hash_password, hash_delete_token
from app.core.config import settings
from app.utils.file_validation import SizeExceeded, validate_file_size, validate_mime_type


class FileValidationError(Exception):
    pass


class FileSizeError(FileValidationError):
    pass


class FileTypeError(FileValidationError):
    pass


class FileService:
    ALLOWED_MIME_TYPES = {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "text/plain",
        "text/csv",
        "application/json",
        "application/zip",
        "application/x-zip-compressed",
        "application/x-rar-compressed",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-powerpoint",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    }

    def __init__(self, storage: Optional[StorageService] = None):
        self.storage = storage or get_storage_service()

    def _validate_file(self, file: BinaryIO, filename: str, content_type: str) -> tuple[str, int]:
        try:
            size = validate_file_size(file)
        except SizeExceeded as exc:
            raise FileSizeError(str(exc)) from exc
        except ValueError as exc:
            raise FileValidationError(str(exc)) from exc

        if filename.lower().endswith(".php") or content_type == "application/x-php":
            raise FileTypeError("PHP files are not supported")
        try:
            return validate_mime_type(file, self.ALLOWED_MIME_TYPES), size
        except ValueError as exc:
            raise FileTypeError(str(exc)) from exc

    def _sanitize_filename(self, filename: str) -> str:
        name = os.path.basename(filename.replace(chr(92), "/")).replace("..", "")
        return re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)[:255] or "unnamed"

    async def upload_file(
        self,
        session: AsyncSession,
        file: BinaryIO,
        filename: str,
        content_type: str,
        expiry_seconds: int,
        password: Optional[str] = None,
        download_limit: Optional[int] = None,
    ) -> File:
        mime_type, size = self._validate_file(file, filename, content_type)

        for _ in range(5):
            token = generate_public_token()
            delete_token = generate_private_delete_token()
            storage_key = token

            password_hash = hash_password(password) if password else None
            delete_token_hash = hash_delete_token(delete_token)
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=expiry_seconds)

            file_record = File(
                token=token,
                filename=self._sanitize_filename(filename),
                mime_type=mime_type,
                size=size,
                storage_key=storage_key,
                expires_at=expires_at,
                download_limit=download_limit,
                password_hash=password_hash,
                delete_token_hash=delete_token_hash,
            )

            try:
                session.add(file_record)
                await session.flush()
                file.seek(0)
                await self.storage.upload(storage_key, file)
                await session.commit()
                file_record.delete_token = delete_token
                return file_record
            except IntegrityError:
                await session.rollback()
                continue
            except Exception:
                await session.rollback()
                try:
                    await self.storage.delete(storage_key)
                except Exception:
                    pass
                raise

        raise FileValidationError("Failed to generate unique token after multiple attempts")

    async def get_file_by_token(self, session: AsyncSession, token: str) -> Optional[File]:
        result = await session.execute(select(File).where(File.token == token))
        record = result.scalar_one_or_none()
        if record and record.expires_at.tzinfo is None:
            # SQLite stores UTC timestamps without an offset.
            record.expires_at = record.expires_at.replace(tzinfo=timezone.utc)
        return record

    async def increment_download_count(self, session: AsyncSession, file: File) -> bool:
        result = await session.execute(
            update(File)
            .where(
                File.id == file.id,
                File.status == FileStatus.ACTIVE,
                File.expires_at > datetime.now(timezone.utc),
                or_(File.download_limit.is_(None), File.download_count < File.download_limit),
            )
            .values(download_count=File.download_count + 1)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        return result.rowcount == 1

    async def mark_expired(self, session: AsyncSession, file: File) -> None:
        file.status = FileStatus.EXPIRED
        await session.commit()

    async def mark_deleted(self, session: AsyncSession, file: File) -> None:
        file.status = FileStatus.DELETED
        await session.commit()

    async def delete_file(self, session: AsyncSession, token: str, delete_token: str) -> bool:
        file = await self.get_file_by_token(session, token)
        if not file:
            return False

        from app.core.security import verify_delete_token
        if not verify_delete_token(delete_token, file.delete_token_hash):
            return False

        await self.storage.delete(file.storage_key)
        await self.mark_deleted(session, file)
        return True

    async def cleanup_expired_files(self, session: AsyncSession) -> int:
        now = datetime.now(timezone.utc)
        result = await session.execute(
            select(File).where(
                File.status == FileStatus.ACTIVE,
                File.expires_at < now,
            )
        )
        expired_files = result.scalars().all()

        count = 0
        for file in expired_files:
            try:
                await self.storage.delete(file.storage_key)
            except Exception:
                pass
            file.status = FileStatus.EXPIRED
            count += 1

        if count > 0:
            await session.commit()
        return count