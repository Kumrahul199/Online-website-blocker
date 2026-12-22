from pathlib import Path

from blocker.system_proxy import SystemProxy, _parse_auto_info, _parse_proxy_info


class FakeResult:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def test_parse_networksetup_output():
    web = _parse_proxy_info("Enabled: No\nServer: \nPort: 0\nAuthenticated Proxy Enabled: 0\n")
    assert web == {"enabled": False, "server": "", "port": 0}
    auto = _parse_auto_info("URL: (null)\nEnabled: No\n")
    assert auto == {"enabled": False, "url": ""}
    auto_on = _parse_auto_info("URL: http://127.0.0.1:9/proxy.pac\nEnabled: Yes\n")
    assert auto_on["enabled"] is True
    assert auto_on["url"].endswith("/proxy.pac")


def test_darwin_enable_and_restore(tmp_path):
    calls = []
    state = {
        "Wi-Fi": {
            "web": "Enabled: No\nServer: \nPort: 0\n",
            "secure": "Enabled: No\nServer: \nPort: 0\n",
            "auto": "URL: (null)\nEnabled: No\n",
        }
    }

    def runner(cmd, check=False, capture_output=True, text=True, timeout=10):
        calls.append(cmd)
        if cmd[:2] == ["networksetup", "-listallnetworkservices"]:
            return FakeResult("An asterisk (*) denotes that a network service is disabled.\nWi-Fi\n")
        if cmd[1] == "-getwebproxy":
            return FakeResult(state[cmd[2]]["web"])
        if cmd[1] == "-getsecurewebproxy":
            return FakeResult(state[cmd[2]]["secure"])
        if cmd[1] == "-getautoproxyurl":
            return FakeResult(state[cmd[2]]["auto"])
        return FakeResult()

    proxy = SystemProxy(runner=runner, state_path=tmp_path / "backup.json", system="Darwin")
    proxy.enable("http://127.0.0.1:18765/proxy.pac?v=1")
    assert (tmp_path / "backup.json").exists()
    assert ["networksetup", "-setautoproxyurl", "Wi-Fi",
            "http://127.0.0.1:18765/proxy.pac?v=1"] in calls
    assert ["networksetup", "-setautoproxystate", "Wi-Fi", "on"] in calls

    proxy.restore()
    assert not (tmp_path / "backup.json").exists()
    assert ["networksetup", "-setautoproxystate", "Wi-Fi", "off"] in calls
    assert ["networksetup", "-setwebproxystate", "Wi-Fi", "off"] in calls
