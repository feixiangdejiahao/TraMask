import ast

import pytest

from eviweave.program_search import program_profile


def analyze(source):
    result = program_profile({"path": "example.test.js", "text": source})
    assert not result["issues"]
    return result


@pytest.mark.parametrize("setup,assertion", [
    ("const expect = require('chai').expect;", "expect(result).to.equal(42)"),
    ("const assert = require('chai').assert;", "assert.equal(result, 42)"),
    ("const chai = require('chai'); const check = chai.expect;", "check(result).to.be.equal(42)"),
    ("import {expect as check} from 'chai';", "check(result).to.equal(42)"),
    ("import * as chai from 'chai';", "chai.expect(result).to.equal(42)"),
    ("const assert = require('node:assert/strict');", "assert.equal(result, 42)"),
])
def test_imported_assertions_and_matchers_observe_without_creating_joins(setup, assertion):
    profile = analyze(setup + " const result = target(); " + assertion + ";")
    assert set(profile["operations"]) == {"target"}
    observations = {fact for row in profile["operations"]["target"]
                    for fact in ast.literal_eval(row[1][0])}
    assert any(fact[0] == "observer_call" for fact in observations)
    assert any(fact[0] == "historical_predicate" and "42" in fact[1] for fact in observations)


@pytest.mark.parametrize("source", [
    "function expect(value) { return value; } expect(target()).to.equal(42);",
    "const expect = require('./project').expect; expect(target()).to.equal(42);",
    "const expect = require('chai').expect; function check(expect) { expect(target()).to.equal(42); }",
    "import {expect} from 'chai'; function check(expect) { expect(target()).to.equal(42); }",
    "const expect = require('chai').expect; { const expect = project; expect(target()).to.equal(42); }",
    "function check(require) { const expect = require('chai').expect; expect(target()).to.equal(42); }",
])
def test_project_and_shadowed_assertion_names_remain_operations(source):
    operations = analyze(source)["operations"]
    assert {"target", "expect", "equal"} <= operations.keys()
    observations = {fact for row in operations["target"] for fact in ast.literal_eval(row[1][0])}
    assert ("consumer", "expect") in observations
    assert ("observer_call", "expect") not in observations


def test_assertion_argument_does_not_reclassify_its_project_consumer():
    profile = analyze("const expect = require('chai').expect; target(expect(value));")
    assert set(profile["operations"]) == {"target"}


@pytest.mark.parametrize('path', [
    'github.com/stretchr/testify/assert',
    'github.com/company/project/internal/testify/assert',
    'example.org/another/vendor/github.com/stretchr/testify/require',
])
def test_go_assertion_package_recognition_does_not_depend_on_repository(path):
    source = ('package checks\nimport check "' + path + '"\n'
              'func TestTarget(t *testing.T) { check.Equal(t, target(), 42) }')
    profile = program_profile({'path': 'check_test.go', 'text': source})
    assert set(profile['operations']) == {'target'}


def test_go_non_assertion_package_is_not_removed_by_testify_directory_name():
    source = ('package checks\nimport check "example.org/testify/records"\n'
              'func TestTarget(t *testing.T) { check.Equal(t, target(), 42) }')
    profile = program_profile({'path': 'check_test.go', 'text': source})
    assert {'target', 'example.org/testify/records.Equal'} <= profile['operations'].keys()


def test_go_local_receiver_shadowing_assertion_import_remains_an_operation():
    source = ('package checks\nimport "testing"\nimport assert "github.com/stretchr/testify/assert"\n'
              'type client struct{}\nfunc (client) Equal(t *testing.T, value, expected int) int { return value }\n'
              'func TestTarget(t *testing.T) { assert := client{}; got := assert.Equal(t, target(), 42); _ = got }')
    profile = program_profile({'path': 'check_test.go', 'text': source})
    assert {'target', 'Equal'} <= profile['operations'].keys()
