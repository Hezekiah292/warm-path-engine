"""Identity is the investor's own linkedin.com/in/ link; the live Monid key is for Hyviva, Meridius, QikDx and Telldus only;
tests (fake/replay transports) run for any client."""
import pytest

from wpe import monid
from wpe.extract import own_profile

OURS = "https://www.linkedin.com/in/paul-grossinger-41b82825"


def test_wrong_person_same_name_dropped():
    # the tool-test reply: same name, same company search, different link
    out = [{"firstName": "Paul", "lastName": "Grossinger",
            "linkedinUrl": "https://www.linkedin.com/in/paul-grossinger-645446312"}]
    kept, seen = own_profile(out, OURS)
    assert kept is None and seen == ["https://www.linkedin.com/in/paul-grossinger-645446312"]


def test_right_person_kept_by_link_or_slug():
    kept, _ = own_profile([{"linkedinUrl": "linkedin.com/in/Paul-Grossinger-41b82825/"},
                           {"linkedinUrl": "https://www.linkedin.com/in/other"}], OURS)
    assert kept["linkedinUrl"].lower().endswith("41b82825/")
    kept, _ = own_profile({"results": {"publicIdentifier": "paul-grossinger-41b82825"}}, OURS)
    assert kept is not None


def test_company_link_is_never_an_identity():
    out = [{"linkedinUrl": OURS}]
    assert own_profile(out, "https://www.linkedin.com/company/gaingels")[0] is None
    assert own_profile(out, None)[0] is None


@pytest.mark.parametrize("client", [None, "", "acme", "hyviva-other", "meridius2", "qikdx-2", "telldus2", "venturerock"])
def test_live_key_refused_for_other_clients(client):
    with pytest.raises(monid.WrongClient):
        monid.HttpTransport(client)


def test_live_key_for_hyviva_and_client_from_run_dir(tmp_path):
    assert monid.HttpTransport("Hyviva") and monid.HttpTransport("Meridius")
    run_dir = tmp_path / "clients" / "hyviva" / "runs" / "r1"
    assert monid.client_of(str(run_dir)) == "hyviva"
    assert monid.client_of(str(run_dir / "B")) == "hyviva"
    assert isinstance(monid.make_transport("http", str(run_dir)), monid.HttpTransport)
    with pytest.raises(monid.WrongClient):
        monid.make_transport("http", str(tmp_path / "clients" / "acme" / "runs" / "r1"))
    with pytest.raises(monid.WrongClient):
        monid.make_transport("http")


def test_fake_transport_any_client(tmp_path):
    import json
    from tests.conftest import scenario
    f = tmp_path / "sc.json"
    f.write_text(json.dumps(scenario(str(tmp_path / "state"))))
    assert monid.make_transport("fake:" + str(f), str(tmp_path / "clients" / "acme" / "runs" / "r1"))


@pytest.mark.parametrize("client", ["qikdx", "QikDx", "telldus", "Telldus"])
def test_live_key_for_qikdx_and_telldus(client, tmp_path):
    assert monid.HttpTransport(client)
    run_dir = tmp_path / "clients" / client.lower() / "runs" / "r1"
    assert isinstance(monid.make_transport("http", str(run_dir)), monid.HttpTransport)
