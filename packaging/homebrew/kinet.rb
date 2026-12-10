# Homebrew formula for the owner's tap (ARCFrontierSystems/homebrew-tap).
# Points at the kinet-cli 1.0.1 sdist on PyPI (checksum verified 2026-12-10).
# Not yet in the tap. Test with Homebrew before publishing (see RELEASE.md):
#   brew install --build-from-source ./kinet.rb && brew test kinet && brew audit --strict kinet
class Kinet < Formula
  include Language::Python::Virtualenv

  desc "Resilient command runner for humans and AI"
  homepage "https://github.com/ARCFrontierSystems/kinet"
  url "https://files.pythonhosted.org/packages/source/k/kinet-cli/kinet_cli-1.0.1.tar.gz"
  sha256 "eb5b3ff30631035a839359125363a34c9562de2fe52a1ca5cdd73e80504b706e"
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
