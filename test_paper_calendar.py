#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""前瞻帳的休市日曆：2027 已涵蓋，超出範圍要明確拒絕，不可默默當成交易日。"""
import paper_accounts as A
import paper_forward as F
import tw_calendar as C


def main():
    assert F.next_trading_day("2026-12-31", C.CLOSED) == "2027-01-04"
    try:
        F.next_trading_day("2027-12-31", C.CLOSED)
    except A.ReplayNeeded:
        print("✅ 通過")
        return
    raise AssertionError("超出日曆年份應拒絕")


if __name__ == "__main__":
    main()
