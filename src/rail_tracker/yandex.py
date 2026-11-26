"""Optional official Yandex Rasp schedule endpoint; results are schedules, not positions."""

import json
import time
import httpx

URL = "https://api.rasp.yandex.net/v3.0/schedule/"
MAX_RESPONSE = 2_000_000


def station_schedule(api_key: str, station: str, date: str) -> dict:
    if not api_key or not station or len(station) > 100:
        raise ValueError("API key and station code required")
    from datetime import date as date_type

    date_type.fromisoformat(date)
    for attempt in range(3):
        try:
            with httpx.Client(
                timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False
            ) as client:
                with client.stream(
                    "GET",
                    URL,
                    headers={"Authorization": api_key},
                    params={
                        "station": station,
                        "date": date,
                        "format": "json",
                        "limit": 100,
                    },
                ) as response:
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_RESPONSE:
                            raise ValueError("schedule response too large")
                    result = json.loads(data)
                    if not isinstance(result, dict):
                        raise ValueError("invalid schedule response")
                    return result
        except httpx.HTTPStatusError:
            raise RuntimeError("schedule source returned an HTTP error") from None
        except (httpx.TimeoutException, httpx.NetworkError):
            if attempt == 2:
                raise RuntimeError("schedule source unavailable") from None
            time.sleep(0.25 * (2**attempt))
