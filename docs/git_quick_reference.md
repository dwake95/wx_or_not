# Quick Reference: Daily Git Workflow

## 🚀 Starting Your Day

```bash
# Update main branch
git checkout main
git pull origin main

# Create feature branch
git checkout -b task/your-task-name

# Tell Claude Code
"I'm working on task X in branch task/your-task-name. 
Please follow our commit conventions."
```

---

## 💾 During Development (Do This Often!)

```bash
# See what changed
git status

# Stage specific files
git add src/path/to/file.py
git add tests/test_file.py

# Commit with conventional message
git commit -m "feat(module): add feature description

- Bullet point of what changed
- Another change
- Reference to docs/instructions if relevant"

# Push to backup work
git push origin task/your-task-name
```

**Commit 3-10 times per day!**

---

## ✅ Finishing a Task

```bash
# Final push
git push origin task/your-task-name

# Create pull request
gh pr create \
  --title "[Task-X] Brief description" \
  --body "See PR template below" \
  --base main \
  --head task/your-task-name

# Or use GitHub web UI
```

**After PR is merged:**
```bash
git checkout main
git pull origin main
git branch -d task/your-task-name
```

---

## 📝 Commit Message Template

```
<type>(<scope>): <brief description>

<optional detailed description>
- Bullet points of changes
- Reference to docs/files
- Any important notes

<optional footer: Closes #123>
```

**Types:**
- `feat`: New feature
- `fix`: Bug fix  
- `docs`: Documentation
- `test`: Tests
- `refactor`: Code improvement
- `chore`: Maintenance

**Examples:**
```bash
git commit -m "feat(verification): add CSI calculation"

git commit -m "fix(metar): handle missing wind direction

METAR reports sometimes show VRB for variable wind.
Now treats as null instead of throwing error."

git commit -m "docs: update phase 0 checklist"

git commit -m "test(storage): add NAS move tests"
```

---

## 🔧 Quick Fixes

**Made a mistake in last commit?**
```bash
# Fix the code, then:
git add <fixed-files>
git commit --amend --no-edit
git push --force-with-lease origin your-branch
```

**Need to undo last commit?**
```bash
# Keep changes
git reset --soft HEAD~1

# Discard changes
git reset --hard HEAD~1
```

**Accidentally on wrong branch?**
```bash
# Move changes to correct branch
git stash
git checkout correct-branch
git stash pop
```

---

## 🎯 Best Practices Checklist

**Before Commit:**
- [ ] Code runs without errors
- [ ] No debug prints or commented code
- [ ] Logical grouping of changes
- [ ] Good commit message

**Before PR:**
- [ ] Branch up to date with main
- [ ] Tests pass
- [ ] Documentation updated
- [ ] Self-reviewed changes

**Before Merge:**
- [ ] PR description complete
- [ ] All checks passing
- [ ] No obvious issues

---

## 🆘 Help Commands

```bash
git status              # What's changed?
git log --oneline -5    # Recent commits
git diff                # Uncommitted changes
git branch -a           # All branches
git reflog              # History of everything (recover lost work)
```

---

## 📌 Remember

✅ **DO:**
- Commit frequently (3-10/day)
- Use feature branches
- Write clear commit messages
- Push daily to backup work
- Review your own PRs

❌ **DON'T:**
- Commit directly to main
- Use vague commit messages ("fixed stuff")
- Commit broken code
- Let branches live for weeks
- Forget to pull before starting new work

---

## 🔑 Key Shortcuts

```bash
# Aliases (add to ~/.gitconfig)
[alias]
    st = status
    co = checkout
    br = branch
    ci = commit
    last = log -1 HEAD
    visual = log --oneline --graph --all
```

Then use:
```bash
git st      # status
git co main # checkout
git visual  # see branch tree
```
