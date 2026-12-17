"""Lazy AWS client creation through the standard boto3 credential chain."""
import boto3

def create_clients(region: str):
    session = boto3.Session(region_name=region)
    return session.client("s3"), session.client("transcribe")
