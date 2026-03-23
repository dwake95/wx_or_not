#!/bin/bash
# Git Workflow Helper Script
# This script helps maintain good Git practices for solo development

set -e  # Exit on error

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Helper functions
print_success() { echo -e "${GREEN}✓${NC} $1"; }
print_error() { echo -e "${RED}✗${NC} $1"; }
print_warning() { echo -e "${YELLOW}⚠${NC} $1"; }
print_info() { echo -e "${BLUE}ℹ${NC} $1"; }

# Function to check if we're in a git repository
check_git_repo() {
    if ! git rev-parse --git-dir > /dev/null 2>&1; then
        print_error "Not in a git repository!"
        exit 1
    fi
}

# Function to get current branch
get_current_branch() {
    git branch --show-current
}

# Function to check if main is up to date
check_main_updated() {
    git fetch origin main --quiet
    LOCAL=$(git rev-parse main)
    REMOTE=$(git rev-parse origin/main)
    
    if [ "$LOCAL" != "$REMOTE" ]; then
        print_warning "Your main branch is behind origin/main"
        return 1
    fi
    return 0
}

# Function to start new work
start_work() {
    echo -e "\n${BLUE}=== Starting New Work ===${NC}\n"
    
    # Get current branch
    CURRENT_BRANCH=$(get_current_branch)
    
    # If not on main, ask if we should save current work
    if [ "$CURRENT_BRANCH" != "main" ]; then
        print_warning "Currently on branch: $CURRENT_BRANCH"
        read -p "Save current work before switching? (y/n) " -n 1 -r
        echo
        if [[ $REPLY =~ ^[Yy]$ ]]; then
            git add -A
            git commit -m "wip: save work before switching branches" || true
            git push origin "$CURRENT_BRANCH" || true
        fi
    fi
    
    # Switch to main and update
    print_info "Updating main branch..."
    git checkout main
    git pull origin main
    
    # Ask for new branch name
    echo
    read -p "Branch type (task/feature/fix/docs): " BRANCH_TYPE
    read -p "Branch name: " BRANCH_NAME
    
    NEW_BRANCH="${BRANCH_TYPE}/${BRANCH_NAME}"
    
    # Create and switch to new branch
    git checkout -b "$NEW_BRANCH"
    
    print_success "Created and switched to branch: $NEW_BRANCH"
    print_info "Ready to start work!"
    
    # Suggest what to tell Claude Code
    echo
    echo -e "${YELLOW}Tell Claude Code:${NC}"
    echo "\"I'm working on $BRANCH_NAME in branch $NEW_BRANCH. Please follow our commit conventions.\""
}

# Function to check work status
check_status() {
    echo -e "\n${BLUE}=== Work Status ===${NC}\n"
    
    CURRENT_BRANCH=$(get_current_branch)
    print_info "Current branch: $CURRENT_BRANCH"
    
    # Check for uncommitted changes
    if ! git diff-index --quiet HEAD --; then
        print_warning "You have uncommitted changes:"
        git status --short
    else
        print_success "No uncommitted changes"
    fi
    
    # Check commits ahead of remote
    if git rev-parse --abbrev-ref --symbolic-full-name @{u} > /dev/null 2>&1; then
        AHEAD=$(git rev-list --count @{u}..HEAD)
        if [ "$AHEAD" -gt 0 ]; then
            print_warning "You have $AHEAD unpushed commit(s)"
            git log --oneline @{u}..HEAD
        else
            print_success "All commits pushed to remote"
        fi
    else
        print_warning "Branch not tracking remote"
    fi
    
    # Show recent commits
    echo
    print_info "Recent commits on this branch:"
    git log --oneline -5
}

# Function to commit work
commit_work() {
    echo -e "\n${BLUE}=== Committing Work ===${NC}\n"
    
    # Show what will be committed
    if git diff-index --quiet HEAD --; then
        print_warning "No changes to commit"
        return
    fi
    
    print_info "Changed files:"
    git status --short
    
    echo
    read -p "Commit all changes? (y/n) " -n 1 -r
    echo
    
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        print_info "Use 'git add <file>' to stage specific files"
        return
    fi
    
    # Stage all changes
    git add -A
    
    # Get commit type
    echo
    echo "Commit types:"
    echo "  feat     - New feature"
    echo "  fix      - Bug fix"
    echo "  docs     - Documentation"
    echo "  test     - Tests"
    echo "  refactor - Code improvement"
    echo "  chore    - Maintenance"
    echo
    read -p "Type: " COMMIT_TYPE
    
    # Get scope (optional)
    read -p "Scope (optional, e.g., verification, storage): " COMMIT_SCOPE
    
    # Get description
    read -p "Brief description: " COMMIT_DESC
    
    # Build commit message
    if [ -n "$COMMIT_SCOPE" ]; then
        COMMIT_MSG="${COMMIT_TYPE}(${COMMIT_SCOPE}): ${COMMIT_DESC}"
    else
        COMMIT_MSG="${COMMIT_TYPE}: ${COMMIT_DESC}"
    fi
    
    # Ask for detailed description
    echo
    read -p "Add detailed description? (y/n) " -n 1 -r
    echo
    
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        echo "Enter details (Ctrl+D when done):"
        DETAILS=$(cat)
        FULL_MSG="${COMMIT_MSG}

${DETAILS}"
    else
        FULL_MSG="$COMMIT_MSG"
    fi
    
    # Commit
    git commit -m "$FULL_MSG"
    
    print_success "Changes committed"
    
    # Ask to push
    echo
    read -p "Push to remote? (y/n) " -n 1 -r
    echo
    
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        CURRENT_BRANCH=$(get_current_branch)
        git push origin "$CURRENT_BRANCH"
        print_success "Pushed to origin/$CURRENT_BRANCH"
    fi
}

# Function to finish work
finish_work() {
    echo -e "\n${BLUE}=== Finishing Work ===${NC}\n"
    
    CURRENT_BRANCH=$(get_current_branch)
    
    # Can't finish work from main
    if [ "$CURRENT_BRANCH" = "main" ]; then
        print_error "Cannot finish work from main branch"
        exit 1
    fi
    
    # Check for uncommitted changes
    if ! git diff-index --quiet HEAD --; then
        print_warning "You have uncommitted changes"
        read -p "Commit them first? (y/n) " -n 1 -r
        echo
        if [[ $REPLY =~ ^[Yy]$ ]]; then
            commit_work
        else
            print_error "Please commit or stash changes before finishing"
            exit 1
        fi
    fi
    
    # Push final changes
    print_info "Pushing final changes..."
    git push origin "$CURRENT_BRANCH"
    
    # Check if PR exists
    PR_EXISTS=$(gh pr view "$CURRENT_BRANCH" 2>/dev/null && echo "yes" || echo "no")
    
    if [ "$PR_EXISTS" = "yes" ]; then
        print_info "PR already exists for this branch"
        gh pr view "$CURRENT_BRANCH"
    else
        # Create PR
        print_info "Creating pull request..."
        
        read -p "PR title: " PR_TITLE
        
        # Use PR template if exists
        if [ -f ".github/pull_request_template.md" ]; then
            gh pr create \
                --title "$PR_TITLE" \
                --body-file .github/pull_request_template.md \
                --base main \
                --head "$CURRENT_BRANCH"
        else
            gh pr create \
                --title "$PR_TITLE" \
                --base main \
                --head "$CURRENT_BRANCH"
        fi
        
        print_success "Pull request created!"
        print_info "Review and merge on GitHub when ready"
    fi
    
    # Ask if we should switch back to main
    echo
    read -p "Switch back to main branch? (y/n) " -n 1 -r
    echo
    
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        git checkout main
        git pull origin main
        print_success "Switched to main and updated"
    fi
}

# Function to cleanup merged branches
cleanup_branches() {
    echo -e "\n${BLUE}=== Cleaning Up Branches ===${NC}\n"
    
    # Update from remote
    git fetch --prune origin
    
    # Find merged branches
    MERGED_BRANCHES=$(git branch --merged main | grep -v "main" | grep -v "\*" || echo "")
    
    if [ -z "$MERGED_BRANCHES" ]; then
        print_success "No merged branches to clean up"
        return
    fi
    
    print_info "Merged branches that can be deleted:"
    echo "$MERGED_BRANCHES"
    
    echo
    read -p "Delete these branches? (y/n) " -n 1 -r
    echo
    
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        while IFS= read -r branch; do
            branch=$(echo "$branch" | xargs)  # Trim whitespace
            if [ -n "$branch" ]; then
                git branch -d "$branch"
                print_success "Deleted: $branch"
            fi
        done <<< "$MERGED_BRANCHES"
    fi
}

# Function to show help
show_help() {
    cat << EOF
Git Workflow Helper

Usage: $0 [command]

Commands:
    start       Start new work (creates feature branch)
    status      Check current work status
    commit      Commit current changes
    finish      Finish work (create PR)
    cleanup     Clean up merged branches
    help        Show this help message

Examples:
    $0 start        # Start new feature/task
    $0 status       # Check what's changed
    $0 commit       # Commit your changes
    $0 finish       # Create PR when done
    $0 cleanup      # Remove merged branches

EOF
}

# Main script
main() {
    check_git_repo
    
    case "${1:-help}" in
        start)
            start_work
            ;;
        status)
            check_status
            ;;
        commit)
            commit_work
            ;;
        finish)
            finish_work
            ;;
        cleanup)
            cleanup_branches
            ;;
        help|--help|-h)
            show_help
            ;;
        *)
            print_error "Unknown command: $1"
            show_help
            exit 1
            ;;
    esac
}

main "$@"
