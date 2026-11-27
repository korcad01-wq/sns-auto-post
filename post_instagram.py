"""content_calendar.json(v2) 의 오늘 게시물을 골라 Instagram 에 올린다.

로테이션 (2026-10-03~, 하루 1회):
  d       = start_date 부터 경과일 (0부터)
  형식    = formats[d % 3]        card / question / case
  주제    = categories[d % 20]
  변형    = (d // 60) % 2         같은 주제·형식은 60일마다, 같은 글은 120일마다
  case    = cases[(d // 3) % len(cases)], 비어 있으면 그 주제의 '다른' question 으로 대체

환경변수:
  IG_USER_ID, IG_ACCESS_TOKEN, IMAGE_BASE_URL  (필수)
  POST_DATE=YYYY-MM-DD   테스트용 날짜 덮어쓰기
  DRY_RUN=1              선택 결과만 출력하고 게시하지 않음
  CONTAINER_TEST=1       영상 게시물의 컨테이너만 만들어 처리 완료를 확인하고 게시하지 않음

특별 게시물(2026-10-24~): calendar["specials"]["YYYY-MM-DD"] 이 있으면 그날은 로테이션 대신 그것을 올린다.
  video 가 있으면 Instagram 은 릴스, Threads 는 영상 글로 나간다.
"""
import json
import os
import time
from datetime import date

import requests

GRAPH_API_VERSION = "v26.0"


def pick_todays_post(calendar: dict, today: date):
    """오늘 게시물을 정규화한 dict 로 돌려준다.
    {"format", "category", "image"(없으면 None), "caption", "threads_text", "blog"}"""
    # 2026-10-24: 날짜를 정해 둔 특별 게시물(릴스 영상 등). 그날의 로테이션 글 대신 나가고 쉬는 요일보다 우선한다
    special = (calendar.get("specials") or {}).get(today.isoformat())
    if special:
        return {
            "format": special.get("format", "reel"), "category": special.get("category", ""),
            "image": special.get("image"), "video": special.get("video"), "cover": special.get("cover"),
            "caption": special["caption"],
            "threads_text": special.get("threads") or _strip_hashtags(special["caption"]),
            "reply": special.get("reply", ""),
            "blog": special.get("blog", ""),
        }

    start = date.fromisoformat(calendar["start_date"])
    d = (today - start).days
    if d < 0:
        return None

    formats = calendar.get("formats", ["card", "question", "case"])
    categories = calendar["categories"]
    schedule = calendar.get("schedule")  # v3: 요일별 형식. 값이 None 인 요일은 쉰다
    if schedule:
        fmt = schedule.get(["mon", "tue", "wed", "thu", "fri", "sat", "sun"][today.weekday()])
        if not fmt:
            return None
        variant = (d // len(categories)) % 2
    else:
        fmt = formats[d % len(formats)]
        variant = d // (len(formats) * len(categories))
    category = categories[d % len(categories)]
    topic = calendar["posts"][category]

    if fmt == "giveaway":
        # 2026-10-06: 자료 배포형. 쓰레드 전자책의 성장 엔진(정보성 글 + 댓글 단 사람에게 자료 보내기).
        # giveaway 가 있는 주제만 돌린다. 민감 주제(가지급금·차명주식 등)에는 두지 않는다.
        # v3: 주(d // 7) 단위로 순환 → 같은 자료는 자료 개수 × 1주 만에 한 번 (전자책: 같은 자료 재배포 금지)
        gcats = [c for c in categories if calendar["posts"][c].get("giveaway")]
        if gcats:
            # 2026-11-27: 자료 배포가 주 2회(화·금)가 되면서 '주 번호'로 고르면 같은 주의 두 날이 같은 자료를 낸다.
            # 그래서 '자료 배포 회차(slot)' 로 센다 = 주 번호 × 주당 배포 요일 수 + 그 주의 몇 번째 배포일인가.
            if schedule:
                gdays = [i for i, k in enumerate(["mon", "tue", "wed", "thu", "fri", "sat", "sun"]) if schedule.get(k) == "giveaway"]
                slot = (d // 7) * len(gdays) + gdays.index(today.weekday())
            else:
                slot = d // len(formats)
            slot += int(calendar.get("giveaway_offset", 0))  # 직전에 나간 자료를 바로 반복하지 않게 순서를 민다
            # 자료 순서: 모든 주제의 1번 자료 → 2번 자료 → … (같은 주제가 연달아 나오지 않고, 새 자료는 뒤에 붙는다)
            flat = []
            for i in range(max(len(calendar["posts"][c]["giveaway"]) for c in gcats)):
                for c in gcats:
                    items = calendar["posts"][c]["giveaway"]
                    if i < len(items):
                        flat.append((c, items[i]))
            gcat, item = flat[slot % len(flat)]
            return {
                "format": "giveaway", "category": gcat,
                "image": item.get("image"),
                "caption": item["text"] + "\n\n" + (item.get("hashtags") or calendar["posts"][gcat].get("hashtags", "")),
                "threads_text": item.get("threads") or item["text"],
                "reply": item.get("reply", ""),
                "blog": item.get("blog", calendar["posts"][gcat].get("blog", "")),
                "asset": item.get("asset", ""),
            }
        fmt = "question"

    if fmt == "case":
        cases = calendar.get("cases") or []
        if cases:
            c = cases[(d // len(formats)) % len(cases)]
            return {
                "format": "case", "category": category,
                "image": c["image"], "caption": c["caption"],
                "threads_text": c.get("threads_text") or _strip_hashtags(c["caption"]),
                "blog": c.get("blog", ""),
            }
        fmt, variant = "question", variant + 1  # 사례가 없으면 다른 질문으로 대체

    if fmt == "card":
        items = topic["card"]
        item = items[variant % len(items)]
        return {
            "format": "card", "category": category,
            "image": item["image"], "caption": item["caption"],
            # v3: Threads 는 'threads'(반전형 3~4줄) 를 쓴다. 없으면 캡션에서 해시태그만 뺀 것
            "threads_text": item.get("threads") or _strip_hashtags(item["caption"]),
            "reply": item.get("reply", ""),
            "blog": topic.get("blog", ""),
        }

    items = topic["question"]
    item = items[variant % len(items)]
    return {
        "format": "question", "category": category,
        "image": item.get("image"),  # Instagram 용 텍스트 카드. Threads 는 텍스트 전용으로 올린다
        # 2026-11-08: 항목별 hashtags 가 있으면 그것을 쓴다 (같은 주제 글마다 태그 세트를 조금씩 달리 — 세트 복붙은 도달 하락 신호)
        "caption": item["text"] + "\n\n" + (item.get("hashtags") or topic.get("hashtags", "")),
        "threads_text": item.get("threads") or item["text"],
        "reply": item.get("reply", ""),
        "blog": topic.get("blog", ""),
    }


def _strip_hashtags(caption: str) -> str:
    lines = [ln for ln in caption.split("\n")
             if not (ln.strip() and all(w.startswith("#") for w in ln.split()))]
    return "\n".join(lines).strip()


def load_calendar() -> dict:
    with open("content_calendar.json", encoding="utf-8") as f:
        return json.load(f)


def _now_kst():
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=9)))


def resolve_today() -> date:
    # GitHub 러너는 UTC 라 date.today() 를 쓰면 KST 00~09시에 '어제'가 된다.
    # 2026-10-13: 늦게 돈 월요일 실행 2건(06:18·08:13 KST)이 둘 다 10-12 글을 골랐고,
    # 중복 검사는 KST 날짜(10-13)로 비교해 통과 → 같은 글이 두 번 올라갔다.
    override = os.environ.get("POST_DATE", "").strip()
    return date.fromisoformat(override) if override else _now_kst().date()


POST_HOURS_DEFAULT = {"mon": 21, "tue": 21, "wed": 21, "thu": 21, "fri": 21, "sat": 21, "sun": 21}
LATE_WINDOW_H = 4  # 예정 시각부터 이 시간 안의 실행만 게시 (PC 가 늦게 켜진 경우 허용, 밤사이 밀린 cron 은 차단)


def scheduled_hour_kst(now=None) -> int:
    """오늘 요일의 게시 예정 시각(KST 시). content_calendar.json 의 post_hours_kst 가 기준.
    2026-11-19~12-03 시험: 월·수·금 09시, 화·목 21시 (SNS_활성화_전략_2026-11-18.md)."""
    now = now or _now_kst()
    try:
        hours = load_calendar().get("post_hours_kst") or {}
    except Exception:  # noqa: BLE001
        hours = {}
    key = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][now.weekday()]
    return int(hours.get(key, POST_HOURS_DEFAULT[key]))


def is_late_run() -> bool:
    """게시 예정 시각 창(예정 시각 ~ +4시간) 밖의 실행이면 True → 게시하지 않는다.
    21시 글이 밤사이 밀렸거나(GitHub cron 지연), PC 가 꺼져 있다 다음 날 켜지며 놓친 예약이 돈 경우를 막는다.
    2026-10-13 중복 사고 뒤 '정오 전 차단'이었으나 11-19 아침 게시 시험 때문에 요일별 창으로 바꿈. POST_DATE 지정 시는 예외."""
    if os.environ.get("POST_DATE", "").strip():
        return False
    now = _now_kst()
    start = scheduled_hour_kst(now)
    return not (start <= now.hour < start + LATE_WINDOW_H)


def check_token():
    """DRY_RUN 때 토큰이 살아 있는지만 확인한다(게시 없음, 토큰 값은 출력하지 않음)."""
    ig_user_id = os.environ.get("IG_USER_ID", "")
    token = os.environ.get("IG_ACCESS_TOKEN", "")
    if not ig_user_id or not token:
        print("토큰 검사: IG_USER_ID / IG_ACCESS_TOKEN 이 없어 건너뜁니다.")
        return
    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{ig_user_id}"
    resp = requests.get(url, params={"fields": "username,media_count", "access_token": token})
    if resp.status_code >= 400:
        print("토큰 검사 실패:", resp.text)
        return
    data = resp.json()
    print(f"토큰 검사 OK: @{data.get('username')} (게시물 {data.get('media_count')}건)")


def ig_already_posted_today(ig_user_id: str, access_token: str, caption: str, today: date) -> bool:
    """오늘(KST) 같은 첫 줄의 게시물이 이미 있으면 True (로컬 스케줄러 + GitHub cron 중복 방지)."""
    from datetime import datetime, timedelta, timezone
    kst = timezone(timedelta(hours=9))
    key = caption.strip().split("\n")[0][:20]
    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{ig_user_id}/media"
    resp = requests.get(url, params={"fields": "caption,timestamp", "limit": 8, "access_token": access_token})
    if resp.status_code >= 400:
        print("Instagram 최근 게시물 조회 실패(중복 검사 생략):", resp.text[:200])
        return False
    for m in resp.json().get("data", []):
        ts = datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00")).astimezone(kst)
        if ts.date() == today and (m.get("caption") or "").strip()[:20] == key:
            return True
    return False


def create_media_container(ig_user_id: str, access_token: str, image_url: str, caption: str) -> str:
    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{ig_user_id}/media"
    resp = requests.post(url, data={
        "image_url": image_url,
        "caption": caption,
        "access_token": access_token,
    })
    if resp.status_code >= 400:
        print("Meta API 에러 응답:", resp.text)
    resp.raise_for_status()
    return resp.json()["id"]


def publish_media(ig_user_id: str, access_token: str, creation_id: str) -> dict:
    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{ig_user_id}/media_publish"
    resp = requests.post(url, data={
        "creation_id": creation_id,
        "access_token": access_token,
    })
    if resp.status_code >= 400:
        print("Meta API 에러 응답:", resp.text)
    resp.raise_for_status()
    return resp.json()


def create_reel_container(ig_user_id: str, access_token: str, video_url: str, caption: str, cover_url: str = "") -> str:
    data = {
        "media_type": "REELS",
        "video_url": video_url,
        "caption": caption,
        "share_to_feed": "true",
        "access_token": access_token,
    }
    if cover_url:
        data["cover_url"] = cover_url
    resp = requests.post(f"https://graph.facebook.com/{GRAPH_API_VERSION}/{ig_user_id}/media", data=data)
    if resp.status_code >= 400:
        print("Meta API 에러 응답:", resp.text)
    resp.raise_for_status()
    return resp.json()["id"]


def wait_reel_finished(container_id: str, access_token: str, timeout: int = 600) -> None:
    """영상은 Instagram 이 내려받아 인코딩하는 데 수십 초~수 분 걸린다. status_code 가 FINISHED 일 때만 게시할 수 있다."""
    deadline = time.time() + timeout
    while True:
        resp = requests.get(f"https://graph.facebook.com/{GRAPH_API_VERSION}/{container_id}",
                            params={"fields": "status_code,status", "access_token": access_token})
        if resp.status_code >= 400:
            print("Meta API 에러 응답:", resp.text)
        resp.raise_for_status()
        data = resp.json()
        code = data.get("status_code")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram 릴스 컨테이너 실패: {data}")
        if time.time() > deadline:
            raise TimeoutError(f"Instagram 릴스 처리 대기 초과: {data}")
        print(f"Instagram: 릴스 처리 중 {code} … 10초 후 재확인")
        time.sleep(10)


def post_reel(post: dict, today: date) -> None:
    ig_user_id = os.environ["IG_USER_ID"]
    access_token = os.environ["IG_ACCESS_TOKEN"]
    base = os.environ["IMAGE_BASE_URL"].rstrip("/")
    video_url = f"{base}/{post['video']}"
    cover_url = f"{base}/{post['cover']}" if post.get("cover") else ""
    test = bool(os.environ.get("CONTAINER_TEST"))
    if not test and ig_already_posted_today(ig_user_id, access_token, post["caption"], today):
        print("Instagram: 오늘 같은 글이 이미 올라가 있어 건너뜁니다(중복 방지).")
        return
    print(f"릴스 게시 시작 — 영상: {video_url}")
    creation_id = create_reel_container(ig_user_id, access_token, video_url, post["caption"], cover_url)
    wait_reel_finished(creation_id, access_token)
    if test:
        print("Instagram: 컨테이너 처리 완료(FINISHED). CONTAINER_TEST 라 게시하지 않습니다.")
        return
    print("게시 완료:", publish_media(ig_user_id, access_token, creation_id))


def main():
    calendar = load_calendar()
    today = resolve_today()
    post = pick_todays_post(calendar, today)
    if post is None:
        print(f"{today.isoformat()}: 시작일 이전이거나 쉬는 요일이라 게시하지 않습니다.")
        return

    print(f"{today.isoformat()} 선택: {post['format']} / {post['category']} / "
          f"{'영상 ' + post['video'] if post.get('video') else '이미지 ' + str(post['image'])}")
    if os.environ.get("CONTAINER_TEST"):
        # 영상이 실제로 처리되는지 확인만 한다. 게시는 하지 않는다
        if post.get("video"):
            post_reel(post, today)
        else:
            print("CONTAINER_TEST: 이 날짜 게시물은 영상이 아니라 시험할 것이 없습니다.")
        return
    if os.environ.get("DRY_RUN"):
        print("--- caption ---")
        print(post["caption"])
        check_token()
        return

    if is_late_run():
        print("Instagram: KST 정오 전 실행(밀린 예약)이라 게시하지 않습니다.")
        return

    if post.get("video"):
        post_reel(post, today)
        return

    if not post["image"]:
        print("Instagram: 이미지가 없는 게시물이라 건너뜁니다(Threads 텍스트 전용).")
        return

    ig_user_id = os.environ["IG_USER_ID"]
    access_token = os.environ["IG_ACCESS_TOKEN"]
    image_base_url = os.environ["IMAGE_BASE_URL"].rstrip("/")
    image_url = f"{image_base_url}/{post['image']}"

    if ig_already_posted_today(ig_user_id, access_token, post["caption"], today):
        print("Instagram: 오늘 같은 글이 이미 올라가 있어 건너뜁니다(중복 방지).")
        return

    print(f"게시 시작 — 이미지: {image_url}")
    creation_id = create_media_container(ig_user_id, access_token, image_url, post["caption"])
    time.sleep(5)  # Instagram 이 이미지를 가져와 처리할 시간
    result = publish_media(ig_user_id, access_token, creation_id)
    print("게시 완료:", result)


if __name__ == "__main__":
    main()
