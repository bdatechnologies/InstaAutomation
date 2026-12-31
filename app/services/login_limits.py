"""How many wrong passwords and codes are allowed before signing in has to wait."""

from fastapi import HTTPException, status

from app.core.redis import get_redis

MAX_FAILED_LOGINS = 5  # per username from one IP, before that IP is locked out of it
MAX_FAILED_LOGINS_PER_IP = 30  # stops one machine guessing across many usernames
# Across all IPs: only a large spread-out attack locks the account itself, so a stranger
# can't keep the real admin out with a few wrong guesses.
MAX_FAILED_LOGINS_PER_USER = 100
# Wrong phone codes for one account, from anywhere. Whoever gets here knows the password, so
# this is stricter than for passwords.
MAX_WRONG_CODES = 10
LOCKOUT_SECONDS = 15 * 60
_FAIL = "instaflow:login-fail:"


def _fail_limits(uname: str, ip: str) -> tuple[tuple[str, int], ...]:
    user = uname.lower()
    return (
        (f"{_FAIL}user-ip:{user}:{ip}", MAX_FAILED_LOGINS),
        (f"{_FAIL}ip:{ip}", MAX_FAILED_LOGINS_PER_IP),
        (f"{_FAIL}user:{user}", MAX_FAILED_LOGINS_PER_USER),
    )


async def _locked(key: str) -> HTTPException:
    wait = max(int(await get_redis().ttl(key)), 60)
    minutes = (wait + 59) // 60
    unit = "minute" if minutes == 1 else "minutes"
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=f"Too many attempts. Try again in {minutes} {unit}.",
    )


async def _count(key: str) -> int:
    r = get_redis()
    await r.set(key, 0, ex=LOCKOUT_SECONDS, nx=True)
    return int(await r.incr(key))


async def check_lockout(uname: str, ip: str) -> None:
    """Ask before looking at a password, and again once it was right: of many guesses sent at
    the same moment, the ones past the limit must not count, not even the right one."""
    r = get_redis()
    for key, limit in _fail_limits(uname, ip):
        if int(await r.get(key) or 0) >= limit:
            raise await _locked(key)


async def record_failure(uname: str, ip: str) -> bool:
    """Count a wrong try. True when it was the one that locked the username for this address.
    One past a limit is told so, never whether its password was wrong."""
    counts = []
    for key, limit in _fail_limits(uname, ip):
        counts.append(await _count(key))
        if counts[-1] > limit:
            raise await _locked(key)
    return counts[0] == MAX_FAILED_LOGINS


async def signed_in(uname: str, ip: str) -> None:
    await get_redis().delete(_fail_limits(uname, ip)[0][0])


async def forgive(uname: str) -> None:
    """A new password was set: earlier wrong ones no longer keep this person out, on any of
    their devices. Wrong phone codes still count."""
    r = get_redis()
    user = uname.lower()
    pattern = "".join(f"\\{c}" if c in "\\*?[]^-" else c for c in user)
    keys = [k async for k in r.scan_iter(match=f"{_FAIL}user-ip:{pattern}:*", count=1000)]
    await r.delete(f"{_FAIL}user:{user}", *keys)


def _codes_key(uname: str) -> str:
    return f"instaflow:2fa:fail:{uname.lower()}"


def _too_many_codes() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many wrong codes. Try again in 15 minutes.",
    )


async def check_codes_left(uname: str) -> None:
    if int(await get_redis().get(_codes_key(uname)) or 0) >= MAX_WRONG_CODES:
        raise _too_many_codes()


async def record_wrong_code(uname: str) -> None:
    if await _count(_codes_key(uname)) > MAX_WRONG_CODES:
        raise _too_many_codes()


async def code_was_right(uname: str) -> None:
    await get_redis().delete(_codes_key(uname))
