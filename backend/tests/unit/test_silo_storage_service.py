"""Testes unitários para o adaptador Silo, configurações e compatibilidade legada."""

from datetime import UTC, datetime
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest

from app.core.config import Settings
from app.domain.storage.object_storage import ObjectStorageService
from app.models.mongo_mappers import file_from_mongo


class TestSiloSettings:
    def test_defaults_point_to_silo(self, monkeypatch):
        for var in (
            "SILO_ENDPOINT",
            "MINIO_ENDPOINT",
            "SILO_ACCESS_KEY",
            "SILO_ROOT_USER",
            "MINIO_ACCESS_KEY",
            "MINIO_ROOT_USER",
            "SILO_SECRET_KEY",
            "SILO_ROOT_PASSWORD",
            "MINIO_SECRET_KEY",
            "MINIO_ROOT_PASSWORD",
            "SILO_BUCKET_NAME",
            "MINIO_BUCKET_NAME",
            "SILO_SECURE",
            "MINIO_SECURE",
        ):
            monkeypatch.delenv(var, raising=False)

        cfg = Settings(_env_file=None)
        assert cfg.silo_endpoint == "silo:9000"
        assert cfg.silo_bucket_name == "private-drive"
        assert cfg.silo_secure is False

    def test_legacy_minio_env_vars_work_as_fallback(self, monkeypatch):
        monkeypatch.delenv("SILO_ENDPOINT", raising=False)
        monkeypatch.delenv("SILO_BUCKET_NAME", raising=False)
        monkeypatch.delenv("SILO_ACCESS_KEY", raising=False)
        monkeypatch.setenv("MINIO_ENDPOINT", "legacy-minio:9000")
        monkeypatch.setenv("MINIO_BUCKET_NAME", "legacy-bucket")
        monkeypatch.setenv("MINIO_ACCESS_KEY", "legacy-user")

        cfg = Settings(_env_file=None)
        assert cfg.silo_endpoint == "legacy-minio:9000"
        assert cfg.silo_bucket_name == "legacy-bucket"
        assert cfg.silo_access_key == "legacy-user"

    def test_silo_env_vars_take_precedence_over_minio(self, monkeypatch):
        monkeypatch.setenv("MINIO_ENDPOINT", "legacy-minio:9000")
        monkeypatch.setenv("SILO_ENDPOINT", "silo-prod:9000")

        cfg = Settings(_env_file=None)
        assert cfg.silo_endpoint == "silo-prod:9000"


class TestMongoFileMapperStorageKeyCompatibility:
    def test_reads_storage_key_from_new_document(self):
        now = datetime.now(UTC)
        entity = file_from_mongo(
            {
                "_id": "507f1f77bcf86cd799439011",
                "name": "doc.pdf",
                "owner_id": "user-1",
                "folder_id": None,
                "storage_key": "user-1/root/doc.pdf",
                "size": 128,
                "mime_type": "application/octet-stream",
                "created_at": now,
            }
        )
        assert entity.storage_key == "user-1/root/doc.pdf"

    def test_falls_back_to_legacy_minio_key(self):
        now = datetime.now(UTC)
        entity = file_from_mongo(
            {
                "_id": "507f1f77bcf86cd799439011",
                "name": "legacy.pdf",
                "owner_id": "user-1",
                "folder_id": None,
                "minio_key": "user-1/root/legacy.pdf",
                "size": 256,
                "mime_type": "application/octet-stream",
                "created_at": now,
            }
        )
        assert entity.storage_key == "user-1/root/legacy.pdf"


class TestSiloStorageService:
    def test_normalize_endpoint_strips_scheme(self):
        pytest.importorskip("minio")
        from app.services.silo_storage_service import _normalize_silo_endpoint

        assert _normalize_silo_endpoint("silo:9000", False) == ("silo:9000", False)
        assert _normalize_silo_endpoint("http://silo:9000/", False) == ("silo:9000", False)
        assert _normalize_silo_endpoint("https://silo.example.com/", False) == (
            "silo.example.com",
            True,
        )

    @pytest.mark.asyncio
    async def test_silo_service_implements_port_and_wraps_bytes_in_stream(self):
        pytest.importorskip("minio")
        from app.services.silo_storage_service import SiloStorageService, get_storage_service

        mock_client = MagicMock()
        mock_client.bucket_exists.return_value = True
        mock_client.presigned_get_object.return_value = "http://silo:9000/private-drive/avatar.png"

        with patch("app.services.silo_storage_service.Minio", return_value=mock_client):
            service = get_storage_service()
            assert isinstance(service, ObjectStorageService)
            assert isinstance(service, SiloStorageService)

            url = await service.upload_file("u1/avatar.png", b"png-bytes", "image/png")
            assert url == "http://silo:9000/private-drive/avatar.png"

            _, kwargs = mock_client.put_object.call_args
            assert isinstance(kwargs["data"], BytesIO)
            assert kwargs["data"].read() == b"png-bytes"
            assert kwargs["length"] == 9
            assert kwargs["content_type"] == "image/png"
