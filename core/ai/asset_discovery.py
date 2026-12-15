'''Optional, explicit Openverse discovery with license/source attribution preservation.'''
from __future__ import annotations
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from .base_provider import AIProviderError
@dataclass(frozen=True)
class AssetResult:
    title: str
    preview_url: str
    download_url: str
    source_url: str
    creator: str
    license: str
    license_version: str
    media_type: str
class OpenverseDiscovery:
    '''Search Openverse's public Creative Commons media index, never auto-download.'''
    endpoint = "https://api.openverse.org/v1"
    def search(self, query: str, media_type: str = "images", page_size: int = 20) -> list[AssetResult]:
        if media_type not in ("images", "audio"):
            raise AIProviderError("Openverse supports image and audio discovery here; videos are not offered by this integration.")
        params = urllib.parse.urlencode({"q": query.strip(), "page_size": min(max(int(page_size), 1), 50)})
        request = urllib.request.Request(f"{self.endpoint}/{media_type}/?{params}", headers={"User-Agent": "MotionForge-Studio/1.0 (local desktop client)", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.load(response)
        except urllib.error.HTTPError as exc:
            raise AIProviderError(f"Openverse asset search unavailable (HTTP {exc.code}). No assets were downloaded.") from exc
        except Exception as exc:
            raise AIProviderError(f"Openverse asset search failed: {str(exc)[:200]}") from exc
        results = []
        for item in data.get("results", []):
            results.append(AssetResult(
                title=str(item.get("title") or "Untitled")[:300],
                preview_url=str(item.get("thumbnail") or item.get("preview_url") or ""),
                download_url=str(item.get("url") or item.get("audio") or ""),
                source_url=str(item.get("foreign_landing_url") or item.get("detail_url") or ""),
                creator=str(item.get("creator") or "Unknown creator"),
                license=str(item.get("license") or "Unknown"),
                license_version=str(item.get("license_version") or ""),
                media_type=media_type[:-1],
            ))
        return results
    def download(self, result: AssetResult, destination, confirm_license) -> str:
        if not result.license or result.license.lower() in {"unknown", "null"}:
            raise AIProviderError("No usable license information; this asset cannot be downloaded.")
        if not confirm_license(result):
            raise AIProviderError("Asset download cancelled; user confirmation is required.")
        from pathlib import Path
        from urllib.parse import urlparse
        url = result.download_url
        parsed_url = urlparse(url)
        if parsed_url.scheme != "https" or parsed_url.hostname not in {"images.unsplash.com", "live.staticflickr.com", "upload.wikimedia.org", "wordpress.org", "cdn.openverse.org"}:
            # Source URLs returned by the catalogue may use other reputable hostnames. Require HTTPS and reject private/local targets.
            try:
                import ipaddress
                import socket
                addresses = {ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(parsed_url.hostname, 443, type=socket.SOCK_STREAM)}
                if parsed_url.scheme != "https" or not addresses or any(not address.is_global for address in addresses):
                    raise AIProviderError("Asset host is not a publicly routable HTTPS address.")
            except AIProviderError:
                raise
            except Exception as exc:
                raise AIProviderError("Could not safely validate the asset host.") from exc
        if parsed_url.scheme != "https":
            raise AIProviderError("Only HTTPS asset downloads are allowed.")
        destination = Path(destination).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(url, headers={"User-Agent": "MotionForge-Studio/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                if response.geturl().split(":", 1)[0].lower() != "https":
                    raise AIProviderError("Asset redirected away from HTTPS; download rejected.")
                if response.headers.get("Content-Length") and int(response.headers["Content-Length"]) > 100 * 1024 * 1024:
                    raise AIProviderError("Asset exceeds the 100 MB download limit.")
                total = 0
                with destination.open("wb") as output:
                    while True:
                        block = response.read(1024 * 1024)
                        if not block:
                            break
                        total += len(block)
                        if total > 100 * 1024 * 1024:
                            raise AIProviderError("Asset exceeds the 100 MB download limit.")
                        output.write(block)
            attribution = {"title": result.title, "source_url": result.source_url,
                           "creator": result.creator, "license": result.license,
                           "license_version": result.license_version}
            sidecar = destination.with_suffix(destination.suffix + ".attribution.json")
            sidecar.write_text(json.dumps(attribution, indent=2, ensure_ascii=False), encoding="utf-8")
            return str(destination)
        except Exception:
            destination.unlink(missing_ok=True)
            raise
