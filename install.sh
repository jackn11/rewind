#!/bin/sh
# Installs Rewind (https://github.com/jackn11/rewind) on macOS or Linux:
#
#     curl -LsSf https://raw.githubusercontent.com/jackn11/rewind/main/install.sh | sh
#
# It installs the `rewind` command with uv (fetching uv first if it is missing), connects the
# browsers and the AI apps found on this computer, and says how to add the browser extension.
# Nothing needs an administrator password. To undo it:
#
#     rewind connect --remove && rewind uninstall && uv tool uninstall rewind-context
#
# REWIND_EXTRAS adds optional parts, for example REWIND_EXTRAS=semantic for search by meaning.
# REWIND_PACKAGE installs from somewhere else: a folder, or a link to an archive of the source.
set -eu

package="${REWIND_PACKAGE:-https://github.com/jackn11/rewind/archive/refs/heads/main.tar.gz}"
extras="${REWIND_EXTRAS:-}"
releases="https://github.com/jackn11/rewind/releases/latest/download"

case "$(uname -s)" in
    Darwin | Linux) ;;
    *)
        echo "Rewind works on macOS and Linux so far." >&2
        exit 1
        ;;
esac

# Where uv puts itself and the programs it installs.
PATH="$HOME/.local/bin:$PATH"
export PATH

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv, which installs Rewind and the Python it runs on..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    if ! command -v uv >/dev/null 2>&1; then
        echo "uv was installed but is not in $HOME/.local/bin. Open a new terminal and run this again." >&2
        exit 1
    fi
fi

case "$package" in
    /*) package="file://$package" ;;
esac

echo "Installing Rewind..."
# </dev/null: when this script arrives through a pipe, nothing below may read the rest of it.
uv tool install --quiet --force "rewind-context${extras:+[$extras]} @ $package" </dev/null
rewind="$(uv tool dir --bin)/rewind"
uv tool update-shell >/dev/null 2>&1 </dev/null || true

echo
"$rewind" install </dev/null || true
"$rewind" connect </dev/null

cat <<EOF

Rewind is installed. One step is left: add the extension to your browser.

  Firefox: open this link in Firefox and click Add.
           $releases/rewind-firefox.xpi

  Chrome:  download and unzip $releases/rewind-chrome.zip
           then open chrome://extensions, turn on Developer mode, click
           "Load unpacked" and choose the unzipped folder.

Then restart your AI app, watch a YouTube video and ask about it.
EOF
