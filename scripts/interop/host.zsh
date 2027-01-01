# Source only from a private copy of this directory, outside all Git worktrees.
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo 'Copy scripts/interop outside the checkout first. See docs/testing/LOCAL-TESTING.md.' >&2
  return 1
fi
for dir in logs qa share share/updated share/control share/apps tart; do
  [[ ! -L "$dir" ]] || { echo "Refusing to use a linked directory: $dir" >&2; return 1; }
  mkdir -p "$dir"
done
