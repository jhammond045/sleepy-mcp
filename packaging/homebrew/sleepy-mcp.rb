# Homebrew formula TEMPLATE for sleepy-mcp. Not published anywhere: see README.md beside it for
# how to fill in @VERSION@ and the four @SHA256_...@ values from a release's SHA256SUMS and put
# it in a tap. It installs the release's prebuilt executable as is (no archive, nothing built).
class SleepyMcp < Formula
  desc "Stdio MCP proxy that keeps servers asleep until an agent needs them"
  homepage "https://github.com/jhammond045/sleepy-mcp"
  version "@VERSION@"
  license "MIT"

  on_macos do
    on_arm do
      url "https://github.com/jhammond045/sleepy-mcp/releases/download/v@VERSION@/sleepy-mcp-aarch64-apple-darwin"
      sha256 "@SHA256_AARCH64_APPLE_DARWIN@"
    end
    on_intel do
      url "https://github.com/jhammond045/sleepy-mcp/releases/download/v@VERSION@/sleepy-mcp-x86_64-apple-darwin"
      sha256 "@SHA256_X86_64_APPLE_DARWIN@"
    end
  end

  on_linux do
    on_arm do
      url "https://github.com/jhammond045/sleepy-mcp/releases/download/v@VERSION@/sleepy-mcp-aarch64-unknown-linux-musl"
      sha256 "@SHA256_AARCH64_UNKNOWN_LINUX_MUSL@"
    end
    on_intel do
      url "https://github.com/jhammond045/sleepy-mcp/releases/download/v@VERSION@/sleepy-mcp-x86_64-unknown-linux-musl"
      sha256 "@SHA256_X86_64_UNKNOWN_LINUX_MUSL@"
    end
  end

  def install
    # The download is the executable itself, staged under its release name.
    bin.install Dir["sleepy-mcp-*"].fetch(0) => "sleepy-mcp"
  end

  def caveats
    <<~EOS
      To put the MCP servers in your agents' configs behind sleepy-mcp:
        sleepy-mcp setup --launcher #{opt_bin}/sleepy-mcp
      (--launcher keeps the configs pointing at a path that survives `brew upgrade`.)
      Before `brew uninstall`, restore the configs with:
        sleepy-mcp unwrap --all
    EOS
  end

  test do
    assert_match "sleepy-mcp #{version}", shell_output("#{bin}/sleepy-mcp --version")
    (testpath/"servers.json").write <<~JSON
      {"mcpServers": {"demo": {"command": "npx", "args": ["-y", "some-mcp-server"]}}}
    JSON
    wrapped = shell_output("#{bin}/sleepy-mcp wrap #{testpath}/servers.json --launcher #{opt_bin}/sleepy-mcp")
    assert_match "\"command\": \"#{opt_bin}/sleepy-mcp\"", wrapped
    # status reads configs under HOME and starts nothing.
    ENV["HOME"] = testpath
    assert_match "No MCP client configs found", shell_output("#{bin}/sleepy-mcp status")
  end
end
