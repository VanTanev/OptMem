# Homebrew Formula template for VanTanev/homebrew-tap (Formula/optmem.rb).
# The release workflow populates __VERSION__ and __SHA256_*__ placeholders from
# SHA256SUMS.txt and attaches the ready-to-publish optmem.rb to each release.
# A Formula (rather than a Cask) avoids macOS download quarantine on CLI binaries.
# Install once published:
#   brew install VanTanev/tap/optmem
#   memo init

class Optmem < Formula
  desc "Permanent, append-only memory CLI for AI agents"
  homepage "https://github.com/VanTanev/OptMem"
  version "__VERSION__"

  on_macos do
    depends_on macos: :sequoia
    depends_on arch: :arm64

    url "https://github.com/VanTanev/OptMem/releases/download/v#{version}/optmem-macos-arm64.tar.gz"
    sha256 "__SHA256_MACOS_ARM64__"
  end

  on_linux do
    on_intel do
      url "https://github.com/VanTanev/OptMem/releases/download/v#{version}/optmem-linux-x86_64.tar.gz"
      sha256 "__SHA256_LINUX_X86_64__"
    end

    on_arm do
      url "https://github.com/VanTanev/OptMem/releases/download/v#{version}/optmem-linux-arm64.tar.gz"
      sha256 "__SHA256_LINUX_ARM64__"
    end
  end

  def install
    bin.install "memo"
    doc.install "third-party"
  end

  def caveats
    <<~EOS
      Run `memo init` once to create ~/.optmem/memory and print the setup block for AGENTS.md.
      Optional hybrid search models live in ~/.optmem/models (or $OPTMEM_MODELS).
    EOS
  end

  test do
    %w[LICENSE THIRD-PARTY-NOTICES.md UNICODE-LICENSE.txt NOTICES.txt].each do |notice|
      assert_predicate doc/"third-party"/notice, :size?
    end
    ENV["MEMORY_DIR"] = (testpath/"memory").to_s
    assert_match "Created", shell_output("#{bin}/memo init")
    assert_match "You are awake.", shell_output("#{bin}/memo wake")
  end
end
