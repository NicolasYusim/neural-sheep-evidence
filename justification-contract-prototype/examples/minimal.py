"""Run python -m examples.minimal from the justification-contract-prototype directory."""
from justification_contract.fixtures import build_fixture
from justification_contract.model import ContractError


def main() -> None:
    fixture = build_fixture()
    try:
        controller = fixture.controller
        fixture.grant()
        print("Before:", controller.permit("permit-41")["status"])
        controller.change_basis("basis:test-suite-v3", "revoked", "The test missed the boundary case")
        print("After:", controller.permit("permit-41")["status"])
        print("Historical result:", controller.claim(fixture.rate)["verification_status"])
        print("Current validity:", controller.claim(fixture.rate)["validity_status"])
        try:
            controller.execute("permit-41", "deploy-worker-7")
        except ContractError as exc:
            print("Blocked:", exc)
    finally:
        fixture.close()


if __name__ == "__main__":
    main()
