/**
 * 敏感操作二次认证辅助（管理员页面共用）。
 *
 * postWithReauth(url, data, callbacks)：
 * - 直接 POST 目标接口；
 * - 返回 401 action=reauth_required 时弹出密码输入框，
 *   POST /admin/reauth 验证通过后自动重试原请求（最多一次）；
 * - 其它状态按 success/error 回调正常处理。
 *
 * callbacks: {success: fn(result), error: fn(result, status), always: fn()}
 */
function postWithReauth(url, data, callbacks) {
    callbacks = callbacks || {};

    function _doPost(cbAfterReauth) {
        return $.ajax({
            type: "POST",
            url: url,
            data: data,
            dataType: "json",
            traditional: true,
        }).done(function (result) {
            if (callbacks.success) callbacks.success(result);
        }).fail(function (xhr) {
            var result = null;
            try { result = JSON.parse(xhr.responseText); } catch (e) { /* 非 JSON */ }
            // 未登录（会话过期）
            if (xhr.status === 401 && result && result.action === "session_expired") {
                layer.msg("会话已失效，请重新登录");
                setTimeout(function () { location.href = "/login"; }, 1200);
                return;
            }
            // 需要二次认证
            if (xhr.status === 401 && result && result.action === "reauth_required") {
                if (cbAfterReauth) {
                    layer.msg("二次认证已过期，请重新验证");
                    _promptReauth(cbAfterReauth);
                } else {
                    _promptReauth(function () { _doPost(null); });
                }
                return;
            }
            if (callbacks.error) callbacks.error(result, xhr.status);
            else if (result && result.message) layer.msg(result.message);
            else layer.msg("操作失败（" + xhr.status + "）");
        }).always(function () {
            if (callbacks.always) callbacks.always();
        });
    }

    function _promptReauth(onOk) {
        layer.prompt({
            title: "敏感操作验证：请输入登录密码",
            formType: 1, // 密码框
            value: "",
        }, function (value, index) {
            $.ajax({
                type: "POST",
                url: "/admin/reauth",
                data: {password: value},
                dataType: "json",
            }).done(function (res) {
                if (res.status === "ok") {
                    layer.close(index);
                    onOk();
                } else {
                    layer.msg("密码验证失败，请重试");
                }
            }).fail(function () {
                layer.msg("密码验证失败，请重试");
            });
        });
    }

    return _doPost(function () { _doPost(null); });
}
