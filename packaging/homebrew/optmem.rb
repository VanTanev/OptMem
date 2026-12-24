# Homebrew Cask template for VanTanev/homebrew-tap (Casks/optmem.rb).
# The release workflow populates __VERSION__ and __SHA256_*__ placeholders from
# SHA256SUMS.txt and attaches the ready-to-publish optmem.rb to each release.
# Install once published:
#   brew install --cask VanTanev/tap/optmem
#   memo init

cask "optmem" do
  version "__VERSION__"

  on_macos do
    depends_on arch: :arm64

    on_arm do
      url "https://github.com/VanTanev/OptMem/releases/download/v#{version}/optmem-macos-arm64.tar.gz"
      sha256 "__SHA256_MACOS_ARM64__"
    end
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

  name "OptMem"
  desc "Permanent, append-only memory CLI for AI agents"
  homepage "https://github.com/VanTanev/OptMem"

  binary "memo"

  caveats <<~EOS
    Run `memo init` once to create ~/.optmem/memory and print the setup block for AGENTS.md.
    Optional hybrid search models live in ~/.optmem/models (or $OPTMEM_MODELS).
  EOS
end
