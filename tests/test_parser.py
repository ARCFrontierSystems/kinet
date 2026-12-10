import unittest

from superfluid_cli.parser import ParseError, builtin, is_secret_name, redact_secret_exports, split_steps


class SplitTests(unittest.TestCase):
    def test_simple_split(self):
        self.assertEqual(split_steps("a && b && c"), ["a", "b", "c"])

    def test_whitespace_trimmed(self):
        self.assertEqual(split_steps("  npm install  &&npm test "), ["npm install", "npm test"])

    def test_single_step(self):
        self.assertEqual(split_steps("make"), ["make"])

    def test_and_inside_single_quotes_not_split(self):
        self.assertEqual(split_steps("echo 'a && b' && c"), ["echo 'a && b'", "c"])

    def test_and_inside_double_quotes_not_split(self):
        self.assertEqual(split_steps('echo "a && b" && c'), ['echo "a && b"', "c"])

    def test_escaped_ampersands_not_split(self):
        self.assertEqual(split_steps(r"echo a \&\& b && c"), [r"echo a \&\& b", "c"])

    def test_escaped_quotes_are_not_quotes(self):
        self.assertEqual(split_steps(r'echo \"a && b\"'), [r'echo \"a', r'b\"'])

    def test_escaped_quote_inside_double_quotes(self):
        self.assertEqual(split_steps(r'echo "say \"x && y\"" && z'), [r'echo "say \"x && y\""', "z"])

    def test_concatenated_quotes(self):
        self.assertEqual(split_steps("echo 'it'\"'\"'s && fine' && x"), ["echo 'it'\"'\"'s && fine'", "x"])

    def test_pipes_and_redirects_allowed(self):
        self.assertEqual(
            split_steps("cat f | grep x > out.txt 2>&1 && sort < in >&2 && y >| z"),
            ["cat f | grep x > out.txt 2>&1", "sort < in >&2", "y >| z"],
        )

    def test_command_substitution_inside_double_quotes_allowed(self):
        self.assertEqual(split_steps('git commit -m "v $(date)" && b'), ['git commit -m "v $(date)"', "b"])

    def test_nested_quotes_inside_quoted_substitution(self):
        self.assertEqual(split_steps('echo "$(echo "a && b")" && c'), ['echo "$(echo "a && b")"', "c"])

    def test_backticks_inside_double_quotes_allowed(self):
        self.assertEqual(split_steps('echo "`date`" && b'), ['echo "`date`"', "b"])

    def test_substitution_inside_single_quotes_is_text(self):
        self.assertEqual(split_steps("echo '$(x; y) `z` || ;' && b"), ["echo '$(x; y) `z` || ;'", "b"])

    def test_arithmetic_and_parameter_expansion_allowed(self):
        self.assertEqual(split_steps("echo $((1+2)) && echo ${A:-a && b}"), ["echo $((1+2))", "echo ${A:-a && b}"])

    def test_newline_inside_quotes_allowed(self):
        self.assertEqual(split_steps("echo 'a\nb' && c"), ["echo 'a\nb'", "c"])

    def test_comment_runs_to_end(self):
        self.assertEqual(split_steps("a # note && b"), ["a # note && b"])

    def test_hash_inside_word_is_not_comment(self):
        self.assertEqual(split_steps("echo a#b && c"), ["echo a#b", "c"])


class RefusalTests(unittest.TestCase):
    def assertRefused(self, text, found):
        with self.assertRaises(ParseError) as cm:
            split_steps(text)
        self.assertEqual(cm.exception.found, found, cm.exception.message)
        return cm.exception

    def test_or(self):
        err = self.assertRefused("make || true && make test", "'||'")
        self.assertEqual(err.segments, ["make || true", "make test"])

    def test_semicolon(self):
        err = self.assertRefused("a; b && c", "';'")
        self.assertEqual(err.segments, ["a; b", "c"])

    def test_background_ampersand(self):
        self.assertRefused("sleep 1 & echo x", "'&'")

    def test_ampersand_redirect_bashism(self):
        self.assertRefused("make &> log", "'&'")

    def test_pipe_ampersand(self):
        self.assertRefused("make |& tee log", "'|&'")

    def test_command_substitution(self):
        err = self.assertRefused("echo $(date && x) && y", "'$('")
        self.assertEqual(err.segments, ["echo $(date && x)", "y"])

    def test_backticks(self):
        self.assertRefused("echo `date`", "'`'")

    def test_heredoc(self):
        self.assertRefused("cat <<EOF", "'<<'")

    def test_herestring(self):
        self.assertRefused("cat <<< hi", "'<<'")

    def test_subshell(self):
        err = self.assertRefused("(cd x && make) && y", "'('")
        self.assertEqual(err.segments, ["(cd x && make)", "y"])

    def test_closing_paren(self):
        self.assertRefused("echo )", "')'")

    def test_line_break(self):
        self.assertRefused("a\nb", "a line break")

    def test_unclosed_single_quote(self):
        err = self.assertRefused("echo 'oops && b", "an unclosed ' quote")
        self.assertIsNone(err.segments)

    def test_unclosed_double_quote(self):
        self.assertRefused('echo "oops && b', 'an unclosed " quote')

    def test_unclosed_substitution_in_quotes(self):
        self.assertRefused("echo $(date", "an unclosed '$('")


class EmptyStepTests(unittest.TestCase):
    def test_empty_inputs(self):
        for text in ["", "   ", "a && && b", "&& a", "a &&", "a &&   "]:
            with self.subTest(text=text):
                with self.assertRaises(ParseError) as cm:
                    split_steps(text)
                self.assertEqual(cm.exception.found, "an empty step")


class BuiltinTests(unittest.TestCase):
    def test_cd(self):
        b = builtin("cd sub")
        self.assertEqual((b.kind, b.names), ("cd", []))
        self.assertEqual(builtin('cd "my dir"').kind, "cd")
        self.assertEqual(builtin("cd ~/x").kind, "cd")

    def test_not_cd(self):
        for cmd in ["cd a b", "cd x | cat", "cd x > log", "cd", "cdx foo", "echo cd x"]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(builtin(cmd))

    def test_export(self):
        self.assertEqual(builtin("export A=1").names, ["A"])
        self.assertEqual(builtin('export A=1 B="x y" _C=').names, ["A", "B", "_C"])
        self.assertEqual(builtin('export PATH="$PATH:/x"').names, ["PATH"])
        self.assertEqual(builtin("export A=1").kind, "export")

    def test_not_export(self):
        for cmd in ["export A", "export A=1 B", "export A=1; echo", "exporter A=1", "export 1A=2", "export A=1 | cat"]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(builtin(cmd))

    def test_redact_secret_exports(self):
        self.assertEqual(redact_secret_exports("export A=1 API_TOKEN='s 3' B=2"),
                         ('export A=1 API_TOKEN="$API_TOKEN" B=2', ["API_TOKEN"]))
        self.assertEqual(redact_secret_exports("export A=1"), ("export A=1", []))
        self.assertEqual(redact_secret_exports("echo API_TOKEN=x"), ("echo API_TOKEN=x", []))
        self.assertEqual(builtin(redact_secret_exports("export DB_PASSWORD=x")[0]).names, ["DB_PASSWORD"])

    def test_secret_names(self):
        for name in ["API_TOKEN", "db_password", "AWS_SECRET_ACCESS_KEY", "GITHUB_AUTH", "MY_CREDENTIALS", "PASS"]:
            self.assertTrue(is_secret_name(name), name)
        for name in ["NODE_ENV", "PATH", "HOME", "DEBUG"]:
            self.assertFalse(is_secret_name(name), name)


if __name__ == "__main__":
    unittest.main()
