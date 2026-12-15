import pytest
from httpx import AsyncClient
from io import BytesIO


@pytest.mark.asyncio
async def test_download_valid_token(client: AsyncClient):
    file_content = b"Download test content"
    files = {"file": ("download.txt", BytesIO(file_content), "text/plain")}
    data = {"expiry": "3600"}

    upload_response = await client.post("/api/v1/files", files=files, data=data)
    assert upload_response.status_code == 201
    token = upload_response.json()["token"]

    response = await client.get(f"/api/v1/files/{token}/download")
    assert response.status_code == 200
    assert response.content == file_content
    assert response.headers["content-disposition"] == 'attachment; filename="download.txt"'


@pytest.mark.asyncio
async def test_download_invalid_token(client: AsyncClient):
    response = await client.get("/api/v1/files/invalid_token/download")
    assert response.status_code == 404
    data = response.json()
    assert data["error"]["code"] == "FILE_NOT_FOUND"


@pytest.mark.asyncio
async def test_download_expired_file(client: AsyncClient):
    file_content = b"Expired content"
    files = {"file": ("expired.txt", BytesIO(file_content), "text/plain")}
    data = {"expiry": "1"}

    upload_response = await client.post("/api/v1/files", files=files, data=data)
    assert upload_response.status_code == 201
    token = upload_response.json()["token"]

    import asyncio
    await asyncio.sleep(2)

    response = await client.get(f"/api/v1/files/{token}/download")
    assert response.status_code == 410
    data = response.json()
    assert data["error"]["code"] == "FILE_EXPIRED"

@pytest.mark.asyncio
async def test_unicode_filename_and_limit(client: AsyncClient):
    upload = await client.post(
        "/api/v1/files", files={"file": ("café.txt", b"hello", "text/plain")},
        data={"expiry": "600", "download_limit": "1"},
    )
    data = upload.json()
    token = data["token"]
    path = f"/api/v1/files/{token}"
    url = data["download_url"]
    assert url.endswith(path + "/download")
    assert "password_required" not in (await client.get(path)).json()
    response = await client.get(url)
    assert response.content == b"hello"
    assert "caf%C3%A9.txt" in response.headers["content-disposition"]
    assert (await client.get(url)).status_code == 410
    assert (await client.get(path)).status_code == 410


@pytest.mark.asyncio
async def test_empty_file(client: AsyncClient):
    response = await client.post("/api/v1/files", files={"file": ("empty.txt", b"")}, data={"expiry": "60"})
    assert response.status_code == 400
    assert response.json()["error"]["message"] == "File is empty"


@pytest.mark.asyncio
async def test_old_browser_link(client: AsyncClient):
    response = await client.get("/api/v1/files/old/download", headers={"Accept": "text/html"})
    assert response.is_redirect
    assert response.headers["location"].endswith("/f/old")


@pytest.mark.asyncio
async def test_built_share_page(client: AsyncClient):
    from app.main import dist
    if not (dist / "index.html").is_file():
        pytest.skip("Build the frontend to test deployed browser routes")
    home = await client.get("/")
    share = await client.get("/f/example")
    assert home.status_code == share.status_code == 200
    assert share.content == home.content
    assert 'id="root"' in share.text
    assert (await client.get("/api/unknown")).status_code == 404


@pytest.mark.asyncio
async def test_browser_download_without_landing_page(client: AsyncClient):
    upload = await client.post(
        "/api/v1/files", files={"file": ("normal.txt", b"direct download")},
        data={"expiry": "600", "download_limit": "1"},
    )
    url = upload.json()["download_url"]
    headers = {"Accept": "text/html,application/xhtml+xml"}
    response = await client.get(url, headers=headers)
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.content == b"direct download"
    exhausted = await client.get(url, headers=headers)
    assert exhausted.is_redirect
    assert exhausted.headers["location"].endswith("/f/" + upload.json()["token"])


@pytest.mark.asyncio
async def test_existing_share_links(client: AsyncClient):
    from app.main import dist
    if not (dist / "index.html").is_file():
        pytest.skip("Build the frontend to test deployed browser routes")
    upload = await client.post(
        "/api/v1/files", files={"file": ("legacy.txt", b"legacy")}, data={"expiry": "600"},
    )
    response = await client.get("/f/" + upload.json()["token"])
    assert response.content == b"legacy"
    assert "attachment" in response.headers["content-disposition"]


@pytest.mark.asyncio
async def test_legacy_client_cannot_create_unprotected_share(client: AsyncClient):
    response = await client.post(
        "/api/v1/files", files={"file": ("private.txt", b"private")},
        data={"expiry": "600", "password": "secret"},
    )
    assert response.status_code == 400
    assert "token" not in response.json()
    assert (await client.post("/api/v1/files/example/verify")).status_code == 404
    schema = (await client.get("/openapi.json")).text
    assert "password" not in schema.lower()


@pytest.mark.asyncio
async def test_previously_protected_upload_stays_private(client: AsyncClient, db_session):
    from app.services.file_service import FileService
    upload = await client.post(
        "/api/v1/files", files={"file": ("private.txt", b"private")}, data={"expiry": "600"},
    )
    token = upload.json()["token"]
    record = await FileService().get_file_by_token(db_session, token)
    record.password_hash = "legacy-hash"
    await db_session.commit()
    path = f"/api/v1/files/{token}"
    assert (await client.get(path)).status_code == 404
    assert (await client.get(path + "/download")).status_code == 404
    assert (await client.get(path + "/download?ticket=old")).status_code == 404
    assert (await client.get("/f/" + token)).content != b"private"
    assert record.download_count == 0
