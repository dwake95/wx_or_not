# Git & GitHub Best Practices for Solo Development with Claude Code

## Overview

This guide establishes professional Git practices for a solo developer working with Claude Code on the Weather Model Selection System project. Even though you're working alone, following these practices ensures:

1. **Clean, understandable history** - Know what changed and why
2. **Easy rollback** - Undo mistakes without losing all work
3. **Professional portfolio** - Shows good engineering practices
4. **Future collaboration readiness** - Easy to onboard others later
5. **Claude Code compatibility** - Works well with AI-assisted development

---

## Branch Strategy: GitHub Flow (Simplified)

### Main Branches

**`main` branch:**
- Always deployable/working code
- Protected - never commit directly to main
- Represents the "production" state of your project
- All changes come through Pull Requests

**Feature/task branches:**
- Short-lived branches for specific features or tasks
- Named clearly: `feature/verification-system`, `fix/nas-mounting`, `task/instruction-08`
- Merged to main via PR when complete
- Deleted after merge

### Branch Naming Convention

```
feature/    - New functionality (feature/buoy-collector)
fix/        - Bug fixes (fix/metar-parsing-error)
task/       - Implementation of specific tasks (task/instruction-08-verification)
refactor/   - Code improvements without new features (refactor/storage-module)
docs/       - Documentation updates (docs/verification-methodology)
chore/      - Maintenance tasks (chore/update-dependencies)
```

---

## Workflow: Feature Branch Flow

### Starting a New Task

```bash
# 1. Ensure main is up to date
git checkout main
git pull origin main

# 2. Create feature branch from main
git checkout -b task/instruction-08-verification

# 3. Tell Claude Code what you're working on
# "I'm starting task 8 - verification system. Please work in this branch."
```

### During Development

```bash
# 4. Make changes (Claude Code writes code)
# Code is written, tests added, etc.

# 5. Stage and commit related changes together
git add src/verification/forecast_verification.py
git add tests/test_verification.py
git commit -m "feat: implement spatial matching for forecast verification

- Add haversine distance calculation
- Implement find_nearest_forecast function
- Add unit tests for spatial matching
- Supports configurable distance threshold (default 50km)

Implements core matching logic from instruction_08_verification.md"

# 6. Continue developing...
git add src/verification/forecast_verification.py
git commit -m "feat: add decision metrics calculation

- Implement calculate_threshold_metrics function
- Add CSI, hit rate, false alarm rate calculations
- Create contingency table logic
- Add threshold outcome classification

Related to instruction_08_verification.md section 4"

# 7. Push frequently to backup work
git push origin task/instruction-08-verification
```

### Completing the Task

```bash
# 8. Final push
git push origin task/instruction-08-verification

# 9. Create Pull Request (see PR section below)

# 10. After PR is merged
git checkout main
git pull origin main
git branch -d task/instruction-08-verification  # Delete local branch
git push origin --delete task/instruction-08-verification  # Delete remote branch
```

---

## Commit Message Convention

### Format: Conventional Commits

```
<type>(<scope>): <subject>

<body>

<footer>
```

### Types

- **feat**: New feature
- **fix**: Bug fix
- **docs**: Documentation changes
- **style**: Code style changes (formatting, no logic change)
- **refactor**: Code refactoring
- **test**: Adding or updating tests
- **chore**: Maintenance tasks (dependencies, config)
- **perf**: Performance improvements

### Examples

**Good commit messages:**
```bash
feat(verification): add statistical metrics calculation

Implements MAE, RMSE, and bias calculations for forecast verification.
Uses vectorized numpy operations for performance.

Addresses instruction_08_verification.md section 3

---

fix(metar): handle missing wind direction values

METAR observations sometimes report VRB (variable) for wind direction.
Now treats VRB as null rather than throwing parsing error.

Fixes issue discovered during data collection testing

---

docs(methodology): add verification metric explanations

Added comprehensive documentation explaining why each metric matters
for decision-making vs pure statistical accuracy.

Closes #12

---

test(storage): add unit tests for NAS file operations

- Test move_to_nas with various file types
- Test cleanup_old_data dry-run mode
- Mock filesystem operations

---

chore(deps): update pandas to 2.2.1

Security patch for CVE-2024-XXXX
```

**Bad commit messages (avoid these):**
```bash
git commit -m "fixed stuff"
git commit -m "WIP"
git commit -m "update"
git commit -m "asdf"
git commit -m "more changes"
```

### Commit Size Guidelines

**Good commit:** One logical change
- ✅ "Add CSI calculation function"
- ✅ "Fix unit conversion bug in temperature verification"
- ✅ "Update verification methodology documentation"

**Bad commit:** Multiple unrelated changes
- ❌ "Add CSI calculation, fix bug in storage, update README, refactor database connection"

### How Often to Commit?

**Commit when:**
- ✅ You complete a logical unit of work (one function, one bug fix)
- ✅ Tests pass for the changes
- ✅ Code compiles/runs without errors
- ✅ Before switching tasks
- ✅ Before taking a break (saves work)
- ✅ At the end of each day

**Don't commit when:**
- ❌ Code doesn't compile/run
- ❌ You're in the middle of a thought
- ❌ Tests are failing (unless it's a WIP branch you're backing up)

**Rule of thumb:** 3-10 commits per day is healthy for active development

---

## Pull Request (PR) Process

### Why Use PRs as a Solo Developer?

Even working alone, PRs provide:
1. **Review checkpoint** - Chance to review all changes before merging
2. **Documentation** - PR describes what was accomplished
3. **Testing gate** - Ensures tests pass before merge
4. **Clean history** - Squash messy development commits if needed
5. **Rollback point** - Easy to revert entire feature if needed

### Creating a Pull Request

#### Step 1: Push Your Branch
```bash
git push origin task/instruction-08-verification
```

#### Step 2: Create PR on GitHub

**Option A: GitHub Web UI**
1. Go to your repository on GitHub
2. Click "Pull requests" tab
3. Click "New pull request"
4. Select your branch to merge into main
5. Fill out PR template (see below)

**Option B: GitHub CLI (faster)**
```bash
# Install GitHub CLI (one time)
# Ubuntu: sudo apt install gh
# Mac: brew install gh
# Then authenticate: gh auth login

# Create PR from command line
gh pr create --title "Implement verification system (Task 8)" \
             --body "$(cat .github/pull_request_template.md)" \
             --base main \
             --head task/instruction-08-verification
```

#### Step 3: PR Title and Description

**PR Title Format:**
```
[Task-8] Implement forecast verification system
[Fix] Correct NAS mounting permissions issue
[Feature] Add buoy observation collector
```

**PR Description Template:**
```markdown
## Summary
Brief description of what this PR accomplishes.

## Changes
- List major changes
- Be specific about what was added/modified
- Include any breaking changes

## Testing
- [ ] Unit tests added/updated
- [ ] Manual testing completed
- [ ] Documentation updated
- [ ] No errors in logs

## Related
- Implements: docs/implementation-instructions/instruction_08_verification.md
- Closes: #issue-number (if applicable)
- Depends on: #PR-number (if applicable)

## Notes
Any additional context, decisions made, or things to be aware of.
```

**Example PR Description:**
```markdown
## Summary
Implements the forecast verification system to match forecasts with observations
and calculate both statistical and decision-relevant metrics.

## Changes
- Added `src/verification/forecast_verification.py` with core verification engine
- Implemented spatial matching using haversine distance
- Added statistical metrics: MAE, RMSE, Bias
- Added decision metrics: CSI, Hit Rate, False Alarm Rate
- Created `scripts/run_verification.py` CLI tool
- Added unit tests in `tests/test_verification.py`
- Updated database schema with threshold_verification table

## Testing
- [x] Unit tests added for spatial matching
- [x] Manual testing with 24 hours of GFS data
- [x] Successfully matched 847/1000 observations (85%)
- [x] CSI values in expected range (0.45-0.65)
- [x] Documentation updated

## Related
- Implements: docs/implementation-instructions/instruction_08_verification.md
- Related to: docs/verification_methodology.md
- Part of: Phase 0 MVP completion

## Notes
- Spatial threshold set to 50km (configurable)
- Temporal threshold set to 1 hour
- Started with temperature verification; wind and pressure to follow
- Verification runs automatically via cron every hour
```

#### Step 4: Self-Review

Before merging, review your own PR:
1. Read through all changes on GitHub
2. Check for:
   - Commented-out code (remove it)
   - Debug print statements (remove them)
   - TODO comments (create issues for them)
   - Sensitive data (API keys, passwords)
   - Large files accidentally committed
3. Ensure tests pass
4. Check documentation is updated

#### Step 5: Merge the PR

**Merge Strategy:**

**Option A: Squash and Merge (Recommended for feature branches)**
- Combines all commits into one clean commit
- Use when you have many small "WIP" commits
- Keeps main branch history clean
- Good for: task/feature branches with 5+ commits

**Option B: Rebase and Merge**
- Preserves individual commits
- Use when you have clean, meaningful commits
- Linear history
- Good for: well-organized branches with 2-4 quality commits

**Option C: Merge Commit (Not recommended for solo dev)**
- Creates a merge commit
- More complex history
- Only use if you need to preserve branch structure

**In GitHub UI:**
```
1. Click "Squash and merge"
2. Edit the commit message if needed
3. Click "Confirm squash and merge"
4. Delete branch (checkbox at bottom)
```

---

## GitHub Actions: Automated Checks

Create `.github/workflows/tests.yml` to run tests automatically:

```yaml
name: Tests

on:
  pull_request:
    branches: [ main ]
  push:
    branches: [ main ]

jobs:
  test:
    runs-on: ubuntu-latest
    
    steps:
    - uses: actions/checkout@v3
    
    - name: Set up Python
      uses: actions/setup-python@v4
      with:
        python-version: '3.10'
    
    - name: Install dependencies
      run: |
        python -m pip install --upgrade pip
        pip install -r requirements.txt
    
    - name: Run tests
      run: |
        pytest tests/ -v
    
    - name: Check code style
      run: |
        pip install black ruff
        black --check src/
        ruff check src/
```

This ensures:
- Tests run on every PR
- Code style is consistent
- You catch errors before merging

---

## Daily Workflow Example

### Morning: Starting New Work

```bash
# Check what's happening
git status
git log --oneline -5

# Update from remote
git checkout main
git pull origin main

# Create branch for today's task
git checkout -b task/buoy-collector

# Work with Claude Code
# "Let's implement the buoy observation collector following the METAR pattern"
```

### During the Day: Regular Commits

```bash
# After implementing basic collector
git add src/collectors/buoy_collector.py
git commit -m "feat(collectors): add NDBC buoy data collector

- Implement fetch_buoy_observations function
- Add station ID parsing
- Support standard meteorological variables
- Include error handling for network failures"

git push origin task/buoy-collector

# Continue working...

# After adding tests
git add tests/test_buoy_collector.py
git commit -m "test(collectors): add unit tests for buoy collector

- Test station ID parsing
- Test data transformation
- Mock NDBC API responses
- Verify error handling"

git push origin task/buoy-collector

# After adding to cron
git add scripts/collect_buoys.sh
git commit -m "chore(cron): add automated buoy collection

- Create collection script
- Add to crontab documentation
- Run every 6 hours"

git push origin task/buoy-collector
```

### End of Day: Checkpoint

```bash
# If task is complete
gh pr create --title "[Task] Add buoy observation collector" \
             --body "Implements NDBC buoy data collection for marine observations"

# If task is incomplete but want to save work
git add .
git commit -m "wip: partial implementation of buoy data validation"
git push origin task/buoy-collector
# Don't create PR yet, continue tomorrow
```

---

## Working with Claude Code

### Tell Claude About Your Workflow

When starting a session with Claude Code:

```
"I'm working on the weather model selection system. We follow these Git practices:
1. Create feature branches for each task
2. Commit frequently with conventional commit messages
3. Create PRs before merging to main
4. Current branch: task/buoy-collector

Please commit your changes with good commit messages as you work."
```

### Review Claude's Commits

After Claude Code makes commits, review them:

```bash
# See what Claude committed
git log --oneline -3
git show HEAD  # See last commit details

# If commit message needs improvement
git commit --amend -m "better message here"
git push --force-with-lease origin task/buoy-collector
```

### When Claude Makes Mistakes

```bash
# Undo last commit but keep changes
git reset --soft HEAD~1

# Undo last commit and discard changes
git reset --hard HEAD~1

# Restore specific file
git checkout HEAD -- path/to/file.py

# Go back to last push
git reset --hard origin/task/buoy-collector
```

---

## Protecting Main Branch

Set up branch protection on GitHub:

1. Go to repository → Settings → Branches
2. Add rule for `main` branch
3. Enable:
   - ✅ Require pull request before merging
   - ✅ Require status checks to pass (if using GitHub Actions)
   - ✅ Require branches to be up to date before merging
   - ⬜ Require approvals (not needed for solo dev)
   - ✅ Include administrators (hold yourself to same standard)

This prevents accidental direct commits to main.

---

## Release Strategy

### Tagging Releases

When you complete a phase or major milestone:

```bash
# Complete Phase 0
git checkout main
git pull origin main

# Create annotated tag
git tag -a v0.1.0 -m "Phase 0 MVP Complete

- GFS and NAM data collection
- METAR and buoy observations
- Verification system with decision metrics
- Basic dashboard
- Cloud backup configured

Delivers all Phase 0 success criteria."

# Push tag
git push origin v0.1.0
```

### Semantic Versioning

Use semantic versioning: `MAJOR.MINOR.PATCH`

- **v0.x.x**: Pre-release / MVP (Phase 0-1)
- **v1.0.0**: First production release (Phase 2 complete)
- **v1.1.0**: New features added (Phase 3)
- **v1.1.1**: Bug fixes
- **v2.0.0**: Breaking changes

**Examples:**
- `v0.1.0` - Phase 0 MVP complete
- `v0.2.0` - Phase 1 complete (enhanced observations)
- `v0.3.0` - Phase 2 complete (computer vision)
- `v1.0.0` - Production ready
- `v1.1.0` - Added new model (HRRR)
- `v1.1.1` - Fixed verification bug
- `v2.0.0` - New API (breaking change)

---

## Repository Organization

### Essential Files

Keep these up to date:

**README.md**
- Project overview
- Quick start instructions
- Current status

**CHANGELOG.md**
- Track changes by version
- Link to PRs
- Note breaking changes

**Example CHANGELOG.md:**
```markdown
# Changelog

All notable changes to this project will be documented in this file.

## [0.1.0] - 2024-XX-XX - Phase 0 MVP

### Added
- GFS and NAM forecast collectors for 5 regions (#1)
- METAR observation collector (#3)
- Buoy observation collector (#5)
- Forecast verification system with decision metrics (#8)
- Storage lifecycle management (#4)
- Cloud backup to AWS S3 (#6)
- Basic web dashboard (#9)

### Fixed
- NAS mounting permissions (#7)
- METAR parsing for variable wind direction (#10)

### Documentation
- Verification methodology guide
- Phase 0 completion checklist
- Git workflow best practices

## [Unreleased]

### In Progress
- HRRR model integration
- Enhanced dashboard visualizations
```

**.gitignore**
- Keep updated as project grows
- Never commit secrets

**.github/pull_request_template.md**
```markdown
## Summary
<!-- Brief description of changes -->

## Changes
- 
- 

## Testing
- [ ] Unit tests added/updated
- [ ] Manual testing completed
- [ ] Documentation updated

## Related
- Implements: 
- Closes: 

## Notes
<!-- Any additional context -->
```

---

## Common Scenarios

### Scenario 1: Feature Takes Multiple Days

```bash
# Day 1
git checkout -b feature/dashboard
# Work, commit, push
git push origin feature/dashboard

# Day 2
git checkout feature/dashboard
git pull origin feature/dashboard  # Get any remote changes
# Work, commit, push
git push origin feature/dashboard

# Day 3 - Complete
# Final commits, create PR, merge
```

### Scenario 2: Need to Fix Bug While Working on Feature

```bash
# Currently on feature/dashboard
git status  # Make sure everything is committed
git checkout main
git pull origin main
git checkout -b fix/metar-parsing
# Fix bug, commit
git push origin fix/metar-parsing
# Create PR, merge
git checkout feature/dashboard
# Continue feature work
```

### Scenario 3: Update Feature Branch with Latest Main

```bash
# Your feature branch is behind main
git checkout feature/dashboard
git fetch origin main
git rebase origin/main
# Or: git merge origin/main (if rebase is problematic)
git push --force-with-lease origin feature/dashboard
```

### Scenario 4: Accidentally Committed to Main

```bash
# Oh no! I committed to main directly
git log  # Note the commit hash
git reset --hard HEAD~1  # Undo commit
git checkout -b fix/accidental-commit
git cherry-pick <commit-hash>  # Re-apply the commit
git push origin fix/accidental-commit
# Create PR properly
```

---

## Checklist: Before Every Commit

- [ ] Code runs without errors
- [ ] Tests pass (if tests exist)
- [ ] No debug print statements
- [ ] No commented-out code
- [ ] No sensitive data (API keys, passwords)
- [ ] Commit message follows convention
- [ ] Changes are logically grouped

## Checklist: Before Every PR

- [ ] All commits have good messages
- [ ] Branch is up to date with main
- [ ] Tests pass
- [ ] Documentation updated
- [ ] CHANGELOG.md updated (if needed)
- [ ] No merge conflicts
- [ ] Self-reviewed all changes
- [ ] PR description is complete

## Checklist: Before Every Merge

- [ ] PR description is accurate
- [ ] All checks pass (GitHub Actions)
- [ ] No obvious issues in code review
- [ ] Appropriate merge strategy selected
- [ ] Ready to deploy/use these changes

---

## Tools to Help

### Git Aliases

Add to `~/.gitconfig`:

```ini
[alias]
    st = status
    co = checkout
    br = branch
    ci = commit
    last = log -1 HEAD
    unstage = reset HEAD --
    visual = log --oneline --graph --decorate --all
    amend = commit --amend --no-edit
```

Usage:
```bash
git st  # instead of git status
git co main  # instead of git checkout main
git visual  # see branch graph
```

### Git GUI Tools (Optional)

- **GitKraken**: Visual Git client
- **GitHub Desktop**: Simple GitHub integration
- **VSCode**: Built-in Git support
- **Lazygit**: Terminal-based UI

---

## Summary: Quick Reference

**Starting work:**
```bash
git checkout main && git pull
git checkout -b task/new-feature
```

**During work:**
```bash
git add <files>
git commit -m "feat: description"
git push origin task/new-feature
```

**Finishing work:**
```bash
git push origin task/new-feature
gh pr create --title "[Task] Feature name"
# Review, merge PR on GitHub
git checkout main && git pull
git branch -d task/new-feature
```

**Commit frequency:** 3-10 times per day

**PR frequency:** 1-3 times per week (complete features)

**Release tags:** After each phase completion

---

## Getting Help

**Common Git commands reference:**
```bash
git status              # See what's changed
git log --oneline -10   # See recent commits
git diff                # See uncommitted changes
git diff main           # See difference from main
git branch -a           # See all branches
git remote -v           # See remote URLs
```

**Undo commands:**
```bash
git checkout -- file.py       # Undo changes to file
git reset HEAD file.py        # Unstage file
git reset --soft HEAD~1       # Undo last commit, keep changes
git reset --hard HEAD~1       # Undo last commit, discard changes
git revert <commit-hash>      # Create new commit that undoes previous commit
```

**When confused:**
```bash
git reflog  # See everything you've done
# Can recover "lost" commits from here
```

---

## Remember

> "Commits are cheap, branches are easy, and PRs provide clarity."

Even working solo, these practices will:
- Save you time debugging ("when did this break?")
- Make you more confident ("I can always roll back")
- Prepare you for collaboration ("clean history shows professionalism")
- Help Claude Code work better ("clear context for AI")

**Bottom line:** Commit often, branch for features, PR before merging to main.
