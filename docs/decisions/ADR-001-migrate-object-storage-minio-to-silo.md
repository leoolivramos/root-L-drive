# ADR-001: Migração do Object Storage de MinIO para Silo com Desacoplamento por Porta/Adaptador

- **Status:** Aceito
- **Data:** 2026-12-09
- **Contexto do Projeto:** Root L Drive (Private Driver)

## 1. Problema e Restrições

A arquitetura anterior do Root L Drive acoplava o backend diretamente ao **MinIO** em todas as camadas:

- **Infraestrutura:** `docker-compose.yml`, `docker-compose.dev.yml` e `docker-compose.prod.yml` dependiam da imagem `minio/minio`, afetada pelas mudanças recentes de distribuição/licenciamento do upstream.
- **Domínio e Aplicação:** `FileEntity`, `FileRepository`, `FileService`, `ShareService`, `FileCleanupService` e todas as rotas (`files.py`, `favorites.py`, `profile.py`, `public_preview_proxy.py`, `public_shares.py`, `shares.py`) dependiam diretamente de `MinioService` e do atributo `minio_key`.
- **Configuração:** apenas variáveis `MINIO_*` eram reconhecidas, sem abstração para outro backend de Object Storage.

### Restrições Operacionais

1. Preservar compatibilidade total com dados já persistidos no MongoDB (documentos antigos que contêm `minio_key`).
2. Não quebrar ambientes de produção existentes que ainda possuem variáveis `MINIO_*` no `.env` do servidor.
3. Manter a criptografia obrigatória no backend (`AES-GCM` via `ServerCryptoService`) inalterada.
4. Evitar introdução de dependências pesadas ou complexidade operacional desnecessária (como múltiplos componentes distribuídos).

## 2. Alternativas Avaliadas

| Alternativa | Prós | Contras |
| :--- | :--- | :--- |
| **1. PGSTY Silo (`pgsty/silo`) + Port/Adapter (`ObjectStorageService`)** *(Escolhida)* | Fork open-source drop-in do MinIO com API S3 idêntica, console web na porta `9001`, mesmo formato de dados em disco, compatível com `minio` SDK já instalado; desacoplamento via `ObjectStorageService` permite futuras trocas isoladas em um único adaptador. | Depende de manutenção comunitária (Pigsty) e mantém o pacote Python `minio` como cliente S3 interno do adaptador. |
| **2. Garage** | Escrito em Rust, leve, licença AGPLv3, ótimo para clusters geo-distribuídos. | Não oferece compatibilidade drop-in com o formato em disco do MinIO, não possui console web equivalente nativo e exige migração de dados e nova configuração de layout/chaves. |
| **3. SeaweedFS / RustFS** | Licença Apache 2.0, alto desempenho em escala. | SeaweedFS exige mais componentes (master, volume, filer, S3 gateway); RustFS ainda está em maturação. Complexidade desproporcional ao escopo atual do projeto. |

## 3. Decisão Arquitetural

Adotar **PGSTY Silo** (`pgsty/silo:RELEASE.2026-09-16T00-00-00Z`) como serviço de Object Storage e refatorar o backend seguindo **Ports & Adapters (Arquitetura Hexagonal)**:

```mermaid
flowchart LR
    Routes["Routes / Lifespan (FastAPI)"] --> Factory["get_storage_service()"]
    Services["FileService / ShareService / FileCleanupService"] --> Port["ObjectStorageService (Domain Port)"]
    Factory -. retorna .-> Adapter["SiloStorageService (Adapter)"]
    Adapter -- implementa --> Port
    Adapter -- S3 API --> Silo["Silo Container (pgsty/silo:9000)"]
```

### Mudanças Estruturais

1. **Porta de Domínio (`backend/app/domain/storage/object_storage.py`):**
   - Define `ObjectStorageService(ABC)` com o contrato explícito de operações (`ensure_bucket_exists`, `generate_upload_url`, `generate_download_url`, `delete_object`, `get_object_stream`, `upload_file`, `put_object_bytes`, `get_object_bytes`).
2. **Adaptador Silo (`backend/app/services/silo_storage_service.py`):**
   - Implementa `SiloStorageService(ObjectStorageService)` utilizando as configurações `settings.silo_*`.
   - Normaliza endpoints que eventualmente incluam prefixo `http://` ou `https://`.
   - Envolve `bytes` com `BytesIO` no método `upload_file` (corrigindo erro latente no upload direto de avatares).
   - Expõe a factory centralizada `get_storage_service() -> ObjectStorageService`.
   - Remove o arquivo obsoleto `backend/app/services/minio_service.py`.
3. **Desacoplamento do Domínio e Persistência:**
   - `FileEntity.minio_key` → `FileEntity.storage_key`.
   - `MongoFileRepository.create(...)` grava `"storage_key"`.
   - `file_from_mongo(doc)` lê `doc.get("storage_key") or doc["minio_key"]`, garantindo leitura transparente de registros legados.
   - Schemas da API expõem `storage_key` (com `AliasChoices("storage_key", "minio_key")` no schema legado `CompleteUploadRequest`).
4. **Configuração e Compatibilidade Retroativa (`backend/app/core/config.py`):**
   - Introduz `SILO_ENDPOINT`, `SILO_ACCESS_KEY`, `SILO_SECRET_KEY`, `SILO_SECURE`, `SILO_BUCKET_NAME`, `SILO_FORCE_SSE`, `SILO_SSE_STRICT`.
   - Usa `pydantic.AliasChoices` para aceitar fallback automático das variáveis legadas `MINIO_*` quando `SILO_*` não estiver definida.
5. **Infraestrutura Docker Compose:**
   - Substitui o serviço `minio` por `silo` (`pgsty/silo:RELEASE.2026-09-16T00-00-00Z`) em `docker-compose.yml`, `docker-compose.dev.yml` e `docker-compose.prod.yml`.
   - Mantém `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` internamente no container do Silo (exigência do binário compatível), mapeados em produção a partir de `${SILO_ROOT_USER:-${MINIO_ROOT_USER}}` e `${SILO_ROOT_PASSWORD:-${MINIO_ROOT_PASSWORD}}`.

## 4. Migração de Dados em Produção (Volume Existente)

Como o Silo utiliza o mesmo formato de arquivos em disco do MinIO, caso o servidor de produção já possua objetos no volume Docker `minio_data`, migre o conteúdo antes do primeiro `up` com `silo_data` (ou renomeie/monte o volume existente):

```bash
# Exemplo de cópia segura do volume antigo para o novo (executar com containers parados)
docker volume create <projeto>_silo_data
docker run --rm \
  -v <projeto>_minio_data:/from:ro \
  -v <projeto>_silo_data:/to \
  alpine sh -c "cp -a /from/. /to/"
```

Não é necessária nenhuma migração destrutiva no MongoDB, pois `file_from_mongo` lê tanto `storage_key` quanto o campo legado `minio_key`.

## 5. Reversibilidade

O custo de evolução ou reversão é baixo:

- Para trocar o cliente S3 (por exemplo, de `minio` SDK para `boto3`) ou migrar para outro storage S3 (Garage, RustFS, AWS S3), basta implementar uma nova subclasse de `ObjectStorageService` e ajustar `get_storage_service()`.
- Nenhuma regra de negócio (`FileService`, `ShareService`, `FileCleanupService`, rotas ou domínio) precisa ser alterada.

## 6. Estratégia de Verificação

- **Lint e formatação:** `ruff check app/` e `ruff format --check app/`.
- **Testes unitários:** `pytest tests/unit/` incluindo testes dedicados ao `SiloStorageService`, normalização de endpoints, precedência/fallback de `SILO_*`/`MINIO_*` em `Settings` e leitura retrocompatível de `minio_key` no mapper do MongoDB.
- **Testes de integração:** `pytest tests/integration/` validando o boot da aplicação e fluxos de autenticação com o novo `SiloStorageService`.
- **Validação de infraestrutura:** `docker compose config` nos arquivos `docker-compose.yml`, `docker-compose.dev.yml` e `docker-compose.prod.yml`.
