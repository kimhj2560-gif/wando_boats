"""물때 계산: 음력 날짜(삭 기준) → 1물~14물·조금 (선상24 표기와 같은 15물때식).

음력 8일·23일이 '조금', 다음 날부터 1물, 2물 … 14물.
삭(새달) 시각은 Meeus 'Astronomical Algorithms' 49장 근사식(오차 수 분)으로 구한다.
"""
import datetime as dt
import math

KST = dt.timezone(dt.timedelta(hours=9))


def _new_moon_jde(k):
    T = k / 1236.85
    jde = (2451550.09766 + 29.530588861 * k + 0.00015437 * T**2 - 0.000000150 * T**3 + 0.00000000073 * T**4)
    E = 1 - 0.002516 * T - 0.0000074 * T**2
    M = math.radians(2.5534 + 29.10535670 * k - 0.0000014 * T**2)
    Mp = math.radians(201.5643 + 385.81693528 * k + 0.0107582 * T**2)
    F = math.radians(160.7108 + 390.67050284 * k - 0.0016118 * T**2)
    Om = math.radians(124.7746 - 1.56375588 * k + 0.0020672 * T**2)
    corr = (-0.40720 * math.sin(Mp) + 0.17241 * E * math.sin(M) + 0.01608 * math.sin(2 * Mp)
            + 0.01039 * math.sin(2 * F) + 0.00739 * E * math.sin(Mp - M) - 0.00514 * E * math.sin(Mp + M)
            + 0.00208 * E * E * math.sin(2 * M) - 0.00111 * math.sin(Mp - 2 * F) - 0.00057 * math.sin(Mp + 2 * F)
            + 0.00056 * E * math.sin(2 * Mp + M) - 0.00042 * math.sin(3 * Mp) + 0.00042 * E * math.sin(M + 2 * F)
            + 0.00038 * E * math.sin(M - 2 * F) - 0.00024 * E * math.sin(2 * Mp - M) - 0.00017 * math.sin(Om))
    return jde + corr


def _jde_to_kst_date(jde):
    # TT≈UTC (수십 초 차이 무시)
    unix = (jde - 2440587.5) * 86400
    return dt.datetime.fromtimestamp(unix, KST).date()


def lunar_day(d):
    """d(날짜)의 음력 일(1~30)."""
    k = math.floor((d.year + (d.timetuple().tm_yday - 1) / 365.25 - 2000) * 12.3685) + 1
    while True:
        nm = _jde_to_kst_date(_new_moon_jde(k))
        if nm <= d:
            break
        k -= 1
    while _jde_to_kst_date(_new_moon_jde(k + 1)) <= d:
        k += 1
    return (d - _jde_to_kst_date(_new_moon_jde(k))).days + 1


def mulddae(d):
    n = (lunar_day(d) - 8) % 15
    return '조금' if n == 0 else f'{n}물'
