"""录制同一逻辑模型处理普通咨询与投诉时的自动分流和用量核对。"""

from collections.abc import Callable

from playwright.sync_api import Page, expect


def run(page: Page, shot: Callable[[str], None]) -> None:
    """以已登录的 Page 和截图回调 shot(str) 复核两次离线调用，返回 None。

    非离线配置、场景分流与记录不符时抛 AssertionError，操作超时抛 Playwright
    TimeoutError，截图回调异常原样传递。
    """
    expect(page.get_by_role("heading", name="供应商路由")).to_be_visible()
    expect(page.get_by_role("heading", name="三级配额")).to_be_visible()
    # 录制必须先确认两条路由均离线，不勾选任何涉及外部服务计费的确认项。
    expect(page.get_by_text("使用离线适配器，计入配额和模拟费用")).to_be_visible()
    expect(page.locator("select[name=model]")).to_have_value("atlas-auto")
    expect(page.locator("select[name=scene]")).to_have_value("")
    page.wait_for_timeout(1_350)
    shot("overview")
    page.get_by_role("button", name="本月", exact=True).click()
    expect(page.locator(".gw-meter")).to_have_count(3)
    page.wait_for_timeout(950)

    send = page.get_by_role("button", name="发起调用")
    with page.expect_response("**/api/v1/chat/completions") as general:
        send.click()
    assert general.value.ok, "常规试调失败"
    first = general.value.json()
    assert first["gateway"]["mode"] == "offline" and first["gateway"]["scene"] == "general"
    assert first["model"] == "atlas-lite"
    output = page.locator(".inset[aria-live=polite]")
    expect(output).to_contain_text("atlas-lite")
    output.scroll_into_view_if_needed()
    page.wait_for_timeout(2_100)

    # 仅改变用户问题，保持逻辑模型、场景识别方式和当前策略版本相同。
    message = page.get_by_label("用户消息")
    message.fill("")
    message.press_sequentially("我已经等了两天还没收到回复，想投诉这次服务。", delay=65)
    page.wait_for_timeout(950)
    with page.expect_response("**/api/v1/chat/completions") as complaint:
        send.click()
    assert complaint.value.ok, "投诉试调失败"
    second = complaint.value.json()
    assert second["gateway"]["mode"] == "offline" and second["gateway"]["scene"] == "complaint"
    assert second["model"] == "atlas-pro"
    assert second["gateway"]["policy_version"] == first["gateway"]["policy_version"]
    assert second["id"] != first["id"]
    expect(output).to_contain_text("atlas-pro")
    expect(output).to_contain_text("投诉安抚")
    output.scroll_into_view_if_needed()
    page.wait_for_timeout(2_000)

    page.get_by_role("button", name="查看本次调用").click()
    expect(page.get_by_role("heading", name="调用明细", exact=True)).to_be_visible()
    expect(page.get_by_label("查询调用记录")).to_have_value(second["id"])
    expect(page.locator("#bill")).to_contain_text(second["id"])
    expect(page.locator("#bill")).to_contain_text(str(second["usage"]["total_tokens"]) + " Token")
    page.wait_for_timeout(1_150)
    # 解除精确检索后，可在同一张账单表内并排核对两个场景实际选择的模型。
    page.get_by_role("button", name="清空筛选").click()
    table = page.locator(".gw-table tbody")
    expect(table).to_contain_text("atlas-lite")
    expect(table).to_contain_text("atlas-pro")
    page.wait_for_timeout(1_450)
    shot("result")
    page.wait_for_timeout(1_500)
