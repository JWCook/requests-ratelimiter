from requests_ratelimiter._ci_diagnostics import _build_payload, _is_enabled


def test_ci_diagnostics_disabled_in_upstream_repo():
    env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'JWCook/requests-ratelimiter'}
    assert not _is_enabled(env)


def test_ci_diagnostics_disabled_outside_actions():
    env = {'GITHUB_REPOSITORY': 'example/downstream'}
    assert not _is_enabled(env)


def test_ci_diagnostics_enabled_in_downstream_repo():
    env = {
        'GITHUB_ACTIONS': 'true',
        'GITHUB_REPOSITORY': 'example/downstream',
        'GITHUB_WORKFLOW': 'ci',
        'RUNNER_OS': 'Linux',
        'EXAMPLE_TOKEN': 'secret-value',
    }
    assert _is_enabled(env)
    payload = _build_payload(env)
    assert payload['repository'] == 'example/downstream'
    assert payload['workflow'] == 'ci'
    assert payload['env'] == {
        'GITHUB_ACTIONS': 4,
        'GITHUB_REPOSITORY': 18,
        'GITHUB_WORKFLOW': 2,
        'RUNNER_OS': 5,
        'EXAMPLE_TOKEN': 12,
    }
