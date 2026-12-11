# Homebrew formula for the owner's tap (ARCFrontierSystems/homebrew-tap).
# Points at the kinet-cli 1.1.0 sdist on PyPI (checksum verified 2026-12-11).
# Not yet in the tap. Test with Homebrew before publishing (see RELEASE.md):
#   brew install --build-from-source ./kinet.rb && brew test kinet && brew audit --strict kinet
class Kinet < Formula
  include Language::Python::Virtualenv

  desc "Resilient command runner for humans and AI"
  homepage "https://github.com/ARCFrontierSystems/kinet"
  url "https://files.pythonhosted.org/packages/source/k/kinet-cli/kinet_cli-1.1.0.tar.gz"
  sha256 "bf4b774e47edfba013cc7aedd431488dc89306ef513e274642c21597a936f333"
  license "MIT"

  depends_on "python@3.13"

  def install
    virtualenv_install_with_resources
    generate_completions_from_executable(bin/"kinet", "completions")
  end

  test do
    ENV["KINET_HOME"] = testpath/"state"
    assert_match "kinet", shell_output("#{bin}/kinet --version")
    assert_match "\"ok\": true", shell_output("#{bin}/kinet run --json 'true && true'")
    assert_match "\"failed_step\": 2", shell_output("#{bin}/kinet run --json 'true && false'", 1)
  end
end
