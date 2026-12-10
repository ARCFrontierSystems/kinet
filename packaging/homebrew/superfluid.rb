# Homebrew formula for the owner's tap (<owner>/homebrew-tap).
# Prepared, not published. Before use: set homepage, url and sha256 for the
# released sdist on PyPI (see RELEASE.md), then:
#   brew install --build-from-source ./superfluid.rb && brew test superfluid && brew audit --strict superfluid
class Superfluid < Formula
  include Language::Python::Virtualenv

  desc "Resilient command runner for humans and AI"
  homepage "https://github.com/OWNER/superfluid"
  url "https://files.pythonhosted.org/packages/source/s/superfluid-cli/superfluid_cli-1.0.0.tar.gz"
  sha256 "REPLACE_WITH_THE_SDIST_SHA256"
  license "MIT"

  depends_on "python@3.13"

  def install
    virtualenv_install_with_resources
    generate_completions_from_executable(bin/"sfl", "completions")
  end

  test do
    ENV["SUPERFLUID_HOME"] = testpath/"state"
    assert_match "superfluid", shell_output("#{bin}/sfl --version")
    assert_match "\"ok\": true", shell_output("#{bin}/sfl run --json 'true && true'")
    assert_match "\"failed_step\": 2", shell_output("#{bin}/superfluid run --json 'true && false'", 1)
  end
end
