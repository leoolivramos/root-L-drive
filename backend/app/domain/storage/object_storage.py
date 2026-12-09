from abc import ABC, abstractmethod
from typing import Any


class ObjectStorageService(ABC):
    """Contrato abstrato para operações de Object Storage compatíveis com S3."""

    @abstractmethod
    async def ensure_bucket_exists(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def generate_upload_url(self, object_key: str, expires_seconds: int = 900) -> str:
        raise NotImplementedError

    @abstractmethod
    async def generate_download_url(self, object_key: str, expires_seconds: int = 900) -> str:
        raise NotImplementedError

    @abstractmethod
    async def delete_object(self, object_key: str) -> None:
        raise NotImplementedError

    @abstractmethod
    async def get_object_stream(self, object_key: str) -> Any:
        raise NotImplementedError

    @abstractmethod
    async def upload_file(
        self,
        object_key: str,
        file_data: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        raise NotImplementedError

    @abstractmethod
    async def put_object_bytes(
        self,
        object_key: str,
        payload: bytes,
        content_type: str = "application/octet-stream",
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    async def get_object_bytes(self, object_key: str) -> bytes:
        raise NotImplementedError
