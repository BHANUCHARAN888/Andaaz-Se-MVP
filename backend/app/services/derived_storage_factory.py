"""Explicit selection of derived storage, independent of original-video storage."""
from app.services.derived_artifact_storage import LocalDerivedArtifactStorage
from app.services.s3_derived_artifact_storage import S3DerivedArtifactStorage


def validate_derived_storage_settings(settings) -> None:
    if settings.derived_storage_provider not in {"local", "s3"}:
        raise ValueError("DERIVED_STORAGE_PROVIDER must be local or s3")
    if settings.derived_storage_provider == "s3" and not (settings.aws_region and settings.aws_s3_bucket):
        raise ValueError("AWS_REGION and AWS_S3_BUCKET are required for S3 derived storage")


def derived_storage_location(settings) -> dict:
    validate_derived_storage_settings(settings)
    if settings.derived_storage_provider == "s3":
        return {"provider": "s3", "bucket": settings.aws_s3_bucket, "region": settings.aws_region}
    return {"provider": "local"}


def _s3_client(region):
    import boto3
    return boto3.Session(region_name=region).client("s3")


def create_derived_storage(settings, location=None, *, s3_client=None):
    # Older references were always local, regardless of today's selection.
    location = location if location is not None else derived_storage_location(settings)
    provider = location.get("provider")
    if provider == "local":
        return LocalDerivedArtifactStorage.from_settings(settings)
    if provider == "s3":
        bucket = location.get("bucket")
        region = location.get("region") or settings.aws_region
        if not bucket or not region:
            raise ValueError("S3 derived artifact location requires a bucket and region")
        client = s3_client if s3_client is not None else _s3_client(region)
        return S3DerivedArtifactStorage(client, bucket)
    raise ValueError("Invalid derived artifact storage provider")


def derived_storage_for_result(settings, result):
    if "derived_storage" not in result:
        return create_derived_storage(settings, {"provider": "local"})
    location = result["derived_storage"]
    if not isinstance(location, dict):
        raise ValueError("Invalid derived artifact storage location")
    return create_derived_storage(settings, location)
