# Homebrew Cask template for VanTanev/homebrew-tap (Casks/optmem.rb).
# Install once published:
#   brew install --cask VanTanev/tap/optmem
#   memo init

cask "optmem" do
  version "0.2.0"

  on_macos do
    url "https://github.com/VanTanev/OptMem/releases/download/v#{version}/optmem-macos-universal.tar.gz"
    sha256 :no_check # Replace with SHA-256 from SHA256SUMS.txt on release
  end

  on_linux do
    on_intel do
      url "https://github.com/VanTanev/OptMem/releases/download/v#{version}/optmem-linux-x86_64.tar.gz"
      sha256 :no_check # Replace with SHA-256 from SHA256SUMS.txt on release
    end

    on_arm do
      url "https://github.com/VanTanev/OptMem/releases/download/v#{version}/optmem-linux-arm64.tar.gz"
      sha256 :no_check # Replace with SHA-256 from SHA256SUMS.txt on release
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
