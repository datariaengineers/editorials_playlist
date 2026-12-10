"""Playlist covers on S3, next to the song covers ASP uploads.

The S3 key carries the Spotify image id, so a cover is uploaded once and again
only when Spotify changes it (New Music Friday: every week).
"""

import os

import boto3
import requests

from src.consts import REQUEST_TIMEOUT, S3_BUCKET, S3_PLAYLIST_COVER_PREFIX


def image_id(spotify_url: str) -> str:
    """The image id, last segment of the Spotify CDN url (.../image/<id>)."""
    return spotify_url.rstrip("/").rsplit("/", 1)[-1]


def needs_upload(spotify_url: str, saved_url: str | None) -> bool:
    """True when the saved S3 url is not this cover (missing, or Spotify changed it)."""
    return not saved_url or image_id(spotify_url) not in saved_url


def upload_cover(s3, session: requests.Session, playlist_id: str, spotify_url: str) -> str:
    """Download the cover from Spotify, put it on S3, return its public url."""
    resp = session.get(spotify_url, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    content_type = resp.headers.get("Content-Type", "image/jpeg").split(";")[0]
    ext = content_type.split("/")[-1] or "jpeg"
    key = f"{S3_PLAYLIST_COVER_PREFIX}{playlist_id}_{image_id(spotify_url)}.{ext}"
    s3.put_object(Bucket=S3_BUCKET, Key=key, Body=resp.content, ContentType=content_type)
    return f"https://{S3_BUCKET}.s3.{s3.meta.region_name}.amazonaws.com/{key}"


def s3_client():
    return boto3.client("s3", region_name=os.environ.get("AWS_REGION", "eu-west-1"))
