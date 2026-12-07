#!/usr/bin/env python3
import json
import os
import re
from pathlib import Path
from collections import defaultdict

def load_harness_results(jobs_dir):
    """
    Loads all result.json files from the jobs directory and builds a mapping of
    task_name to its evaluation score.
    Returns: dict mapping task_name -> score (float)
    """
    results_map = {}
    jobs_path = Path(jobs_dir)
    
    if not jobs_path.exists():
        print(f"Jobs directory {jobs_dir} does not exist.")
        return results_map

    for job_folder in jobs_path.iterdir():
        if not job_folder.is_dir():
            continue
            
        result_file = job_folder / "result.json"
        if not result_file.exists():
            continue
            
        try:
            with open(result_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
                
            stats = data.get('stats', {})
            evals = stats.get('evals', {})
            
            for agent_name, agent_data in evals.items():
                reward_stats = agent_data.get('reward_stats', {}).get('reward', {})
                for score_str, tasks in reward_stats.items():
                    score = float(score_str)
                    for task_id in tasks:
                        # Extract just the task name before the double underscore (e.g., 'dna-assembly__ajJrScB' -> 'dna-assembly')
                        task_name = task_id.split('__')[0]
                        # Take the max score if a task was run multiple times
                        if task_name not in results_map or score > results_map[task_name]:
                            results_map[task_name] = score
                            
        except Exception as e:
            print(f"Error parsing {result_file}: {e}")

    return results_map

def update_markdown_logs(runs_dir, results_map):
    """
    Iterates over markdown files in runs_dir, parses the task name, looks it up
    in the results_map, and updates the status line.
    """
    runs_path = Path(runs_dir)
    if not runs_path.exists():
        print(f"Runs directory {runs_dir} does not exist.")
        return

    updated_count = 0
    not_found_count = 0

    for root, _, files in os.walk(runs_path):
        for file in files:
            if not file.endswith('.md') or file == 'index.md':
                continue
                
            file_path = Path(root) / file
            try:
                with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
                    content = f.read()
                
                # Extract task name from the header
                task_match = re.search(r"# Run Report:\s*(.*)", content)
                if not task_match:
                    continue
                task_name = task_match.group(1).strip()
                
                # Extract current status to avoid redundant updates if already fixed
                status_match = re.search(r"- \*\*Status:\*\*\s*`?([^\n`]+)`?", content)
                current_status = status_match.group(1).strip() if status_match else ""
                
                # If it already has a score, we might have updated it already
                if "Score:" in current_status:
                    continue
                
                if task_name in results_map:
                    score = results_map[task_name]
                    
                    if score >= 1.0:
                        new_status = "`success (Score: 1.0)`"
                    elif score > 0:
                        new_status = f"`partial success (Score: {score})`"
                    else:
                        new_status = "`failed (Score: 0.0)`"
                    
                    # Also replace error statuses if they actually scored points, or preserve them if scored 0
                    if 'error' in current_status.lower() and score == 0.0:
                        new_status = f"`{current_status} (Score: 0.0)`"
                    elif current_status == "success" and score == 0.0:
                        new_status = "`failed (Score: 0.0)`"
                        
                    # Replace the status line
                    new_content = re.sub(
                        r"- \*\*Status:\*\*.*", 
                        f"- **Status:** {new_status}", 
                        content,
                        count=1
                    )
                    
                    if content != new_content:
                        with open(file_path, 'w', encoding='utf-8') as f:
                            f.write(new_content)
                        updated_count += 1
                        print(f"Updated {file_path.name} ({task_name}) -> {new_status}")
                else:
                    not_found_count += 1
                    
            except Exception as e:
                print(f"Error processing {file_path}: {e}")

    print(f"\nFinished syncing logs.")
    print(f"Updated {updated_count} files.")
    print(f"Could not find harness results for {not_found_count} log files.")

if __name__ == "__main__":
    project_root = Path(__file__).resolve().parent.parent
    jobs_dir = project_root / "jobs"
    runs_dir = project_root / "experiment" / ".okf" / "runs"
    
    print("Loading harness results...")
    results_map = load_harness_results(jobs_dir)
    print(f"Found results for {len(results_map)} unique tasks.")
    
    print("\nUpdating markdown logs...")
    update_markdown_logs(runs_dir, results_map)
