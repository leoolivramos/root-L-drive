from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException, status

from app.core.security import hash_password, verify_password
from app.domain.repositories.file_repository import FileRepository
from app.domain.repositories.folder_repository import FolderRepository
from app.domain.repositories.share_link_repository import ShareLinkRepository
from app.domain.storage.object_storage import ObjectStorageService
from app.services.server_crypto_service import ServerCryptoService
from app.services.stream_utils import InMemoryObjectStream


class ShareService:
    def __init__(
        self,
        file_repo: FileRepository,
        folder_repo: FolderRepository,
        share_repo: ShareLinkRepository,
        storage_service: ObjectStorageService,
        crypto_service: ServerCryptoService,
        public_base_url: str,
    ) -> None:
        self.file_repo = file_repo
        self.folder_repo = folder_repo
        self.share_repo = share_repo
        self.storage_service = storage_service
        self.crypto_service = crypto_service
        self.public_base_url = public_base_url.rstrip("/")

    async def create_file_share_link(
        self,
        owner_id: str,
        file_id: str,
        expires_in_days: int | None,
        password: str | None,
    ) -> dict:
        file_item = await self.file_repo.get_by_id(file_id=file_id, owner_id=owner_id)
        if file_item is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

        expires_at = None
        if expires_in_days is not None:
            expires_at = datetime.now(timezone.utc) + timedelta(days=expires_in_days)

        password_hash = hash_password(password) if password else None
        token = str(uuid4())

        share_link = await self.share_repo.create(
            token=token,
            owner_id=owner_id,
            file_id=file_item.id,
            password_hash=password_hash,
            expires_at=expires_at,
        )

        return {
            "token": share_link.token,
            "public_url": f"{self.public_base_url}/share/{share_link.token}",
            "expires_at": share_link.expires_at,
            "has_password": bool(share_link.password_hash),
        }

    async def list_file_share_links(self, owner_id: str, limit: int = 200) -> list[dict]:
        share_links = await self.share_repo.list_by_owner(owner_id=owner_id, limit=limit)
        items: list[dict] = []

        for share_link in share_links:
            file_item = await self.file_repo.get_by_id(file_id=share_link.file_id, owner_id=share_link.owner_id)
            file_exists = file_item is not None
            folder_name = None
            folder_id = file_item.folder_id if file_item is not None else None

            if file_item is None:
                file_item = await self.file_repo.get_deleted_by_id(file_id=share_link.file_id, owner_id=share_link.owner_id)

            file_name = file_item.name if file_item is not None else "Arquivo não encontrado"
            if file_item is not None and file_item.folder_id:
                folder_id = file_item.folder_id
                folder = await self.folder_repo.get_by_id(file_item.folder_id, share_link.owner_id)
                folder_name = folder.name if folder is not None else None
            is_active = self._is_share_active(share_link.expires_at)

            items.append(
                {
                    "id": share_link.id,
                    "token": share_link.token,
                    "file_id": share_link.file_id,
                    "file_name": file_name,
                    "folder_id": folder_id,
                    "folder_name": folder_name,
                    "owner_id": share_link.owner_id,
                    "public_url": f"{self.public_base_url}/share/{share_link.token}",
                    "expires_at": share_link.expires_at,
                    "created_at": share_link.created_at,
                    "has_password": bool(share_link.password_hash),
                    "is_active": is_active,
                    "file_exists": file_exists,
                }
            )

        return items

    async def get_public_share_info(self, token: str) -> dict:
        share_link, file_item = await self._load_valid_share_and_file(token)
        return {
            "filename": file_item.name,
            "mime_type": file_item.mime_type,
            "original_mime_type": file_item.original_mime_type,
            "size": file_item.size,
            "expires_at": share_link.expires_at,
            "requires_password": bool(share_link.password_hash),
            "is_encrypted": file_item.is_encrypted,
        }

    async def get_public_download_stream(self, token: str, password: str | None):
        share_link, file_item = await self._load_valid_share_and_file(token)

        if share_link.password_hash:
            if not password or not verify_password(password, share_link.password_hash):
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid password")

        if file_item.is_encrypted and file_item.encryption_nonce:
            encrypted_payload = await self.storage_service.get_object_bytes(file_item.storage_key)
            plain_payload = self.crypto_service.decrypt_bytes(encrypted_payload, file_item.encryption_nonce)
            return (
                InMemoryObjectStream(plain_payload),
                file_item.name,
                file_item.original_mime_type or "application/octet-stream",
            )

        stream = await self.storage_service.get_object_stream(file_item.storage_key)
        return stream, file_item.name, file_item.mime_type

    async def _load_valid_share_and_file(self, token: str):
        share_link = await self.share_repo.get_by_token(token)
        if share_link is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Share link not found")

        now = datetime.now(timezone.utc)
        expires_at = self._to_utc_aware(share_link.expires_at)
        if expires_at is not None and expires_at <= now:
            raise HTTPException(status_code=status.HTTP_410_GONE, detail="Share link expired")

        file_item = await self.file_repo.get_by_id(file_id=share_link.file_id, owner_id=share_link.owner_id)
        if file_item is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

        return share_link, file_item

    @staticmethod
    def _to_utc_aware(value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _is_share_active(self, expires_at: datetime | None) -> bool:
        normalized = self._to_utc_aware(expires_at)
        if normalized is None:
            return True
        return normalized > datetime.now(timezone.utc)
