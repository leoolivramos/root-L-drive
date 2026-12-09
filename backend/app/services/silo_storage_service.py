from datetime import timedelta
from io import BytesIO
from urllib.parse import urlparse

from minio import Minio
from minio.error import S3Error
from minio.sseconfig import Rule, SSEConfig

from app.core.config import settings
from app.domain.storage.object_storage import ObjectStorageService


def _normalize_silo_endpoint(raw_endpoint: str, default_secure: bool) -> tuple[str, bool]:
    """Normaliza endpoint do Silo removendo esquema HTTP/HTTPS opcional."""
    endpoint = raw_endpoint.strip()
    if endpoint.startswith(("http://", "https://")):
        parsed = urlparse(endpoint)
        secure = parsed.scheme == "https" or default_secure
        normalized = parsed.netloc or parsed.path
        return normalized.rstrip("/"), secure
    return endpoint.rstrip("/"), default_secure


class SiloStorageService(ObjectStorageService):
    """Adaptador de Object Storage para Silo (pgsty/silo, API S3 compatível)."""

    _sse_supported: bool | None = None

    def __init__(self) -> None:
        endpoint, secure = _normalize_silo_endpoint(
            settings.silo_endpoint,
            settings.silo_secure,
        )
        self.client = Minio(
            endpoint=endpoint,
            access_key=settings.silo_access_key,
            secret_key=settings.silo_secret_key,
            secure=secure,
        )
        self.bucket_name = settings.silo_bucket_name

    async def ensure_bucket_exists(self) -> None:
        exists = self.client.bucket_exists(self.bucket_name)
        if not exists:
            self.client.make_bucket(self.bucket_name)

        if settings.silo_force_sse and SiloStorageService._sse_supported is not False:
            try:
                self.client.set_bucket_encryption(
                    self.bucket_name,
                    SSEConfig(Rule.new_sse_s3_rule()),
                )
                SiloStorageService._sse_supported = True
            except S3Error as error:
                if error.code == "NotImplemented":
                    SiloStorageService._sse_supported = False
                    message = (
                        "SSE-S3 indisponivel: Silo sem KMS/KES configurado. "
                        "Configure KMS/KES para criptografia server-side obrigatoria."
                    )
                    if settings.silo_sse_strict:
                        raise RuntimeError(message) from error
                    print(f"Aviso: {message}")
                else:
                    raise

    async def generate_upload_url(self, object_key: str, expires_seconds: int = 900) -> str:
        await self.ensure_bucket_exists()
        return self.client.presigned_put_object(
            self.bucket_name,
            object_key,
            expires=timedelta(seconds=expires_seconds),
        )

    async def generate_download_url(self, object_key: str, expires_seconds: int = 900) -> str:
        await self.ensure_bucket_exists()
        return self.client.presigned_get_object(
            self.bucket_name,
            object_key,
            expires=timedelta(seconds=expires_seconds),
        )

    async def delete_object(self, object_key: str) -> None:
        try:
            self.client.remove_object(self.bucket_name, object_key)
        except S3Error:
            return

    async def get_object_stream(self, object_key: str):
        await self.ensure_bucket_exists()
        return self.client.get_object(self.bucket_name, object_key)

    async def upload_file(
        self,
        object_key: str,
        file_data: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Faz upload direto de bytes para o Silo e retorna URL assinada de download."""
        await self.ensure_bucket_exists()
        try:
            self.client.put_object(
                self.bucket_name,
                object_key,
                data=BytesIO(file_data),
                length=len(file_data),
                content_type=content_type,
            )
            return await self.generate_download_url(object_key, expires_seconds=31536000)
        except S3Error as error:
            raise RuntimeError(f"Erro ao fazer upload do arquivo no Silo: {error}") from error

    async def put_object_bytes(
        self,
        object_key: str,
        payload: bytes,
        content_type: str = "application/octet-stream",
    ) -> None:
        await self.ensure_bucket_exists()
        self.client.put_object(
            self.bucket_name,
            object_key,
            data=BytesIO(payload),
            length=len(payload),
            content_type=content_type,
        )

    async def get_object_bytes(self, object_key: str) -> bytes:
        obj = await self.get_object_stream(object_key)
        try:
            return obj.read()
        finally:
            obj.close()
            obj.release_conn()


def get_storage_service() -> ObjectStorageService:
    """Factory centralizada para obter o adaptador de Object Storage ativo (Silo)."""
    return SiloStorageService()
