from factory_engine.risk import match


def test_word_globs_never_flag_a_stylesheet() -> None:
    # a design-token stylesheet parked two eval runs as "sensitive"
    assert not match("src/ui/tokens.module.css", "tokens")
    assert not match("src/auth/login.scss", "auth")
    assert match("src/api/tokens.ts", "tokens")
    assert match("src/auth/session.py", "auth")
