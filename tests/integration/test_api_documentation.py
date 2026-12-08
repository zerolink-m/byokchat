import httpx

from byokchat.main import create_app
from byokchat.settings import Settings


async def test_custom_responses_are_documented():
    app = create_app(Settings(
        database_url="mysql+asyncmy://unused@localhost/unused",
        jwt_secret="docs-test-secret-" * 3,
        background_jobs=False,
    ))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        schema = (await client.get("/v1/openapi.json")).raise_for_status().json()
        assert (await client.get("/openapi.json")).raise_for_status().json() == schema
        markdown = (await client.get("/v1/cursedapi.md")).raise_for_status()
        assert markdown.headers["content-type"].startswith("text/markdown")
        assert "Regenerate the main variant of the latest reply" in markdown.text

    expected = {
        ("get", "/health", "200"): {"status"},
        ("get", "/version", "200"): {"version", "api_versions", "cursedapi_version"},
        ("post", "/auth/register", "201"): {"refresh_token"},
        ("post", "/auth/login", "200"): {"access_token", "refresh_token"},
        ("post", "/auth/refresh", "200"): {"access_token"},
        ("patch", "/auth/password", "200"): set(),
        ("get", "/users/me", "200"): {"user"},
        ("patch", "/users/me", "200"): {"user"},
        ("get", "/providers/{provider_id}/models", "200"): {"models", "models_synced_at"},
        ("post", "/providers/{provider_id}/models/refresh", "200"): {"models", "models_synced_at"},
        ("post", "/conversations/{parent_id}/messages", "201"): {"user_message", "assistant_message"},
        ("post", "/conversations/{parent_id}/messages/{object_id}/regenerate", "201"):
            {"user_message", "assistant_message"},
        ("post", "/conversations/{parent_id}/messages/{object_id}/continue", "200"): {"message"},
        ("get", "/conversations/{parent_id}/messages/{object_id}/variants", "200"):
            {"main_message", "alternatives"},
        ("post", "/conversations/{parent_id}/messages/{object_id}/activate", "200"): {"message"},
        ("put", "/files/upload", "201"): {"url"},
    }
    for (method, path, status), fields in expected.items():
        responses = schema["paths"][path][method]["responses"]
        response = responses[status]["content"]["application/json"]["schema"]
        assert set(response["properties"]["data"].get("properties", {})) == fields
        if "assistant_message" in fields:
            failures = {variant["code"]: variant["schema"]
                        for variant in responses["502"]["x-cursedapi-variants"]}
            assert set(failures["403"]["properties"]["data"]["properties"]) == fields
            conflicts = {variant["code"] for variant in responses["409"]["x-cursedapi-variants"]}
            assert {"250", "384", "397", "398"} <= conflicts
            if path.endswith("/regenerate"):
                assert {"385", "386", "387", "420"} <= conflicts
        if path.endswith("/continue"):
            success = responses["200"]["content"]["application/json"]["schema"]["properties"]["data"]
            assert {"id", "content", "position"} <= set(success["properties"]["message"]["properties"])
            conflicts = {variant["code"] for variant in responses["409"]["x-cursedapi-variants"]}
            assert {"250", "384", "397", "398", "431", "432", "433"} <= conflicts
            failures = {variant["code"]: variant["schema"]
                        for variant in responses["502"]["x-cursedapi-variants"]}
            assert not failures["403"]["properties"]["data"].get("properties")

    avatar = schema["paths"]["/bots/{object_id}/avatar"]["get"]["responses"]
    images = avatar["200"]["content"]
    assert set(images) == {"image/avif", "image/gif", "image/jpeg", "image/png", "image/webp"}
    assert all(media["schema"]["format"] == "binary" for media in images.values())
    assert "application/json" in avatar["502"]["content"]
    edit = schema["paths"]["/conversations/{parent_id}/messages/{object_id}"]["patch"]
    assert {"390", "391"} <= {v["code"] for v in edit["responses"]["403"]["x-cursedapi-variants"]}
    settings = schema["paths"]["/conversations/{object_id}"]["patch"]
    assert "426" in {v["code"] for v in settings["responses"]["403"]["x-cursedapi-variants"]}
    upload = schema["paths"]["/files/upload"]["put"]
    payload = upload["requestBody"]["content"]
    assert payload["multipart/form-data"]["schema"]["required"] == ["file"]
    assert payload["image/png"]["schema"]["format"] == "binary"

    for path, methods in (
        ("/prompt-templates", {"get": "200", "post": "201"}),
        ("/prompt-templates/{object_id}", {"get": "200", "patch": "200", "delete": "200"}),
    ):
        for method, status in methods.items():
            responses = schema["paths"][path][method]["responses"]
            assert status in responses and "401" in responses

    for suffix in ("", "/{object_id}/regenerate", "/{object_id}/continue"):
        operation = schema["paths"]["/conversations/{parent_id}/messages" + suffix]["post"]
        request = operation["requestBody"]["content"]["application/json"]["schema"]["properties"]["data"]
        if not suffix:
            request = request["properties"]["message"]
        if "$ref" in request:
            request = schema["components"]["schemas"][request["$ref"].split("/")[-1]]
        prompt = request["properties"]["prompt"]
        assert {"type": "string", "minLength": 1, "maxLength": 16_000} in prompt["anyOf"]
        assert {"type": "null"} in prompt["anyOf"]
        assert "prompt" not in request["required"]
