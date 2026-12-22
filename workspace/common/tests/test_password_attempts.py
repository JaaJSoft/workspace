"""How many wrong passwords one account may be tried with, and by whom."""

import time
from unittest.mock import patch

from django.test import SimpleTestCase
from rest_framework.settings import api_settings

from workspace.common.password_attempts import (
    FROM_ANYWHERE,
    FROM_ONE_NETWORK,
    WINDOW,
    PasswordAttempts,
    TooManyAttempts,
)

HOME = {"REMOTE_ADDR": "192.0.2.1"}
ELSEWHERE = {"REMOTE_ADDR": "198.51.100.7"}


class PasswordAttemptsTests(SimpleTestCase):
    def guess(self, times, meta=HOME, username="alice", entry="sign-in", start=0):
        for n in range(start, start + times):
            PasswordAttempts(entry, username, meta).failed(f"wrong-{n}")

    def assertRefused(self, meta=HOME, username="alice", entry="sign-in"):
        with self.assertRaises(TooManyAttempts):
            PasswordAttempts(entry, username, meta).check()

    def assertAllowed(self, meta=HOME, username="alice", entry="sign-in"):
        PasswordAttempts(entry, username, meta).check()

    def test_one_network_gets_a_few_tries_on_an_account(self):
        self.guess(FROM_ONE_NETWORK - 1)
        self.assertAllowed()

        self.guess(1, start=FROM_ONE_NETWORK)

        self.assertRefused()
        self.assertAllowed(ELSEWHERE)
        self.assertAllowed(username="bob")
        self.assertAllowed(entry="dav")

    def test_the_same_wrong_password_counts_once(self):
        for _ in range(5 * FROM_ONE_NETWORK):
            PasswordAttempts("dav", "alice", HOME).failed("the old one")

        self.assertAllowed(entry="dav")

    def test_the_limit_ends(self):
        self.guess(FROM_ONE_NETWORK)
        later = time.time() + WINDOW + 1

        with patch("time.time", return_value=later):
            self.assertAllowed()

    def test_the_right_password_starts_the_count_again(self):
        self.guess(FROM_ONE_NETWORK - 1)
        PasswordAttempts("sign-in", "alice", HOME).succeeded()
        self.guess(FROM_ONE_NETWORK - 1, start=100)

        self.assertAllowed()

    def test_a_guess_sent_among_many_at_once_is_refused_even_when_right(self):
        attempts = PasswordAttempts("sign-in", "alice", HOME)
        attempts.check()
        self.guess(FROM_ONE_NETWORK)

        with self.assertRaises(TooManyAttempts):
            attempts.succeeded()

    @patch("workspace.common.password_attempts.FROM_ANYWHERE", 20)
    def test_many_networks_together_are_limited_but_not_the_owner_s(self):
        PasswordAttempts("sign-in", "alice", HOME).succeeded()
        for n in range(20):
            self.guess(1, {"REMOTE_ADDR": f"203.0.113.{n}"}, start=n)

        self.assertRefused(ELSEWHERE)
        self.assertAllowed(HOME)

    def test_an_ipv6_client_is_its_whole_network(self):
        for n in range(FROM_ONE_NETWORK):
            self.guess(1, {"REMOTE_ADDR": f"2001:db8:0:1::{n:x}"}, start=n)

        self.assertRefused({"REMOTE_ADDR": "2001:db8:0:1:ffff::1"})
        self.assertAllowed({"REMOTE_ADDR": "2001:db8:0:2::1"})

    def test_an_ipv4_address_written_as_ipv6_is_one_client(self):
        self.guess(FROM_ONE_NETWORK, {"REMOTE_ADDR": "::ffff:192.0.2.1"})

        self.assertRefused({"REMOTE_ADDR": "::ffff:192.0.2.1"})
        self.assertAllowed({"REMOTE_ADDR": "::ffff:192.0.2.2"})

    def test_behind_an_undeclared_proxy_only_the_wider_limit_holds(self):
        """Everyone has the proxy's address: ten wrong passwords from a visitor
        would keep the account's owner out."""
        proxied = {"REMOTE_ADDR": "10.0.0.9", "HTTP_X_FORWARDED_FOR": "203.0.113.7"}
        with patch.object(api_settings, "NUM_PROXIES", None):
            PasswordAttempts("sign-in", "alice", proxied).succeeded()
            self.guess(FROM_ANYWHERE - 1, proxied)
            self.assertAllowed(proxied)

            self.guess(1, proxied, start=FROM_ANYWHERE)
            self.assertRefused(proxied)

    def test_without_a_proxy_the_header_is_worth_nothing(self):
        with patch.object(api_settings, "NUM_PROXIES", 0):
            for n in range(FROM_ONE_NETWORK):
                self.guess(1, {**HOME, "HTTP_X_FORWARDED_FOR": f"8.8.8.{n}"}, start=n)

            self.assertRefused()

    def test_a_username_does_not_reach_the_count_of_another(self):
        self.guess(FROM_ONE_NETWORK, ELSEWHERE, username="alice\x00192.0.2.1")

        self.assertAllowed(HOME)

    def test_a_declared_proxy_tells_the_clients_apart(self):
        def through_proxy(address):
            return {"REMOTE_ADDR": "10.0.0.9", "HTTP_X_FORWARDED_FOR": address}

        with patch.object(api_settings, "NUM_PROXIES", 1):
            self.guess(FROM_ONE_NETWORK, through_proxy("203.0.113.7"))

            self.assertRefused(through_proxy("203.0.113.7"))
            self.assertAllowed(through_proxy("203.0.113.8"))

    def test_no_address_at_all_is_no_error(self):
        self.guess(FROM_ONE_NETWORK, {})

        self.assertAllowed({})
