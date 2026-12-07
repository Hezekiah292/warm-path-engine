"""Resume: an investor already past step 2 is never opened there again, yet later steps must still
reserve spend for it (the live resume crashed with KeyError 'inv0002' in the ledger)."""
import time

from wpe.ledger import Ledger
from wpe.run import CALLING, LAST_CALLING


def test_unregistered_investor_was_the_crash():
    led = Ledger(CALLING, LAST_CALLING, 12.5, time.time() + 600)
    try:
        led.reserve("inv0002", "s3", 0.01)
        assert False, "expected KeyError"
    except KeyError:
        pass


def test_registered_investor_can_reserve_without_step2():
    led = Ledger(CALLING, LAST_CALLING, 12.5, time.time() + 600)
    led.register_investor("inv0002", 0.25)
    assert led.reserve("inv0002", "s3", 0.01)
    led.settle("inv0002", "s3", 0.01, 0.02)
    assert abs(led._total_spent() - 0.02) < 1e-9
    assert not led.reserve("inv0002", "s3", 0.30)  # the $0.25 cap still holds


def test_register_keeps_cap_and_running():
    led = Ledger(CALLING, LAST_CALLING, 12.5, time.time() + 600)
    led.open_investor("inv0001", 0.25)
    led.register_investor("inv0001", 9.0)
    led.register_investor("inv0003", 0.25)
    assert led.caps["inv0001"] == 0.25
    assert led.running == {"inv0001"}
