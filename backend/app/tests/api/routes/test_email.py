from fastapi.testclient import TestClient
from app.core.config import settings

def test_send_upload_complete_email(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    response = client.post(
        f"{settings.API_V1_STR}/send-upload-complete-email",
        headers=normal_user_token_headers,
    )
    assert response.status_code == 200
    content = response.json()
    assert content["status"] == "success"
    assert "Email sent to" in content["message"]
