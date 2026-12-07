import os
import pandas as pd
import matplotlib.pyplot as plt

def parse_agent_summary(filepath):
    with open(filepath, 'r') as f:
        lines = f.readlines()
    
    data = []
    in_table = False
    for line in lines:
        if line.startswith('| Agent Name |'):
            in_table = True
            continue
        if in_table and line.startswith('|---'):
            continue
        if in_table and line.startswith('|'):
            parts = [p.strip() for p in line.split('|')][1:-1]
            if len(parts) >= 11:
                agent = parts[0].replace('`', '')
                try:
                    success_rate = float(parts[8].replace('%', ''))
                    avg_time = float(parts[9].replace('s', ''))
                    avg_tokens = int(parts[10])
                except ValueError:
                    continue
                data.append({
                    'Agent': agent,
                    'Success Rate': success_rate,
                    'Avg Time': avg_time,
                    'Avg Tokens': avg_tokens
                })
        elif in_table and not line.strip():
            in_table = False
            
    return pd.DataFrame(data)

def parse_issue_detail(filepath):
    with open(filepath, 'r') as f:
        lines = f.readlines()
        
    data = []
    current_task = None
    in_table = False
    
    for line in lines:
        if line.startswith('## Task:'):
            current_task = line.replace('## Task:', '').strip()
            in_table = False
        elif line.startswith('| Run File |'):
            in_table = True
        elif in_table and line.startswith('|---'):
            continue
        elif in_table and line.startswith('|'):
            parts = [p.strip() for p in line.split('|')][1:-1]
            if len(parts) >= 8:
                agent = parts[2].replace('`', '')
                try:
                    reward = float(parts[5])
                    run_time = float(parts[6])
                except ValueError:
                    continue
                    
                tokens_str = parts[7]
                
                in_tok = out_tok = think_tok = 0
                if '/' in tokens_str:
                    tok_parts = [t.strip() for t in tokens_str.split('/')]
                    if len(tok_parts) == 3:
                        try:
                            in_tok = int(tok_parts[0])
                            out_tok = int(tok_parts[1])
                            think_tok = int(tok_parts[2])
                        except ValueError:
                            pass
                
                total_tok = in_tok + out_tok
                
                data.append({
                    'Task': current_task,
                    'Agent': agent,
                    'Reward': reward,
                    'Runtime': run_time,
                    'Input Tokens': in_tok,
                    'Output Tokens': out_tok,
                    'Thinking Tokens': think_tok,
                    'Total Tokens': total_tok
                })
        elif in_table and not line.strip():
            in_table = False
            
    return pd.DataFrame(data)

def plot_summary_charts(df, output_dir):
    os.makedirs(output_dir, exist_ok=True)
    
    # Success Rate
    plt.figure(figsize=(12, 8))
    df_sorted = df.sort_values('Success Rate', ascending=False)
    plt.bar(df_sorted['Agent'], df_sorted['Success Rate'])
    plt.xticks(rotation=90)
    plt.title('Success Rate per Agent')
    plt.ylabel('Success Rate (%)')
    plt.tight_layout()
    plt.savefig(os.path.join(output_dir, 'summary_success_rate.png'))
    plt.close()
    
    # Avg Time
    plt.figure(figsize=(12, 8))
    df_sorted = df.sort_values('Avg Time', ascending=False)
    plt.bar(df_sorted['Agent'], df_sorted['Avg Time'])
    plt.xticks(rotation=90)
    plt.title('Average Time per Agent')
    plt.ylabel('Time (s)')
    plt.tight_layout()
    plt.savefig(os.path.join(output_dir, 'summary_avg_time.png'))
    plt.close()
    
    # Avg Tokens
    plt.figure(figsize=(12, 8))
    df_sorted = df.sort_values('Avg Tokens', ascending=False)
    plt.bar(df_sorted['Agent'], df_sorted['Avg Tokens'])
    plt.xticks(rotation=90)
    plt.title('Average Tokens per Agent')
    plt.ylabel('Tokens')
    plt.tight_layout()
    plt.savefig(os.path.join(output_dir, 'summary_avg_tokens.png'))
    plt.close()

def plot_task_charts(df, output_dir):
    task_dir = os.path.join(output_dir, 'tasks')
    os.makedirs(task_dir, exist_ok=True)
    
    tasks = df['Task'].unique()
    
    for task in tasks:
        task_df = df[df['Task'] == task].copy()
        task_df = task_df.sort_values('Agent')
        
        agents = task_df['Agent'].tolist()
        in_toks = task_df['Input Tokens'].tolist()
        think_toks = task_df['Thinking Tokens'].tolist()
        out_toks = task_df['Output Tokens'].tolist()
        runtimes = task_df['Runtime'].tolist()
        rewards = task_df['Reward'].tolist()
        
        fig, ax1 = plt.subplots(figsize=(14, 8))
        fig.suptitle(f'Comprehensive Metrics for Task: {task}', fontsize=16)
        
        ax1.bar(agents, in_toks, label='Input Tokens', color='skyblue')
        ax1.bar(agents, think_toks, bottom=in_toks, label='Thinking Tokens', color='orange')
        bottom_out = [i + t for i, t in zip(in_toks, think_toks)]
        ax1.bar(agents, out_toks, bottom=bottom_out, label='Output Tokens', color='lightgreen')
        
        ax1.set_ylabel('Tokens')
        ax1.tick_params(axis='x', rotation=90)
        
        ax2 = ax1.twinx()
        ax2.plot(agents, runtimes, color='gray', linestyle='-', zorder=1)
        
        x_g, y_g = [], []
        x_r, y_r = [], []
        for agent, runtime, reward in zip(agents, runtimes, rewards):
            if reward >= 1.0:
                x_g.append(agent)
                y_g.append(runtime)
            else:
                x_r.append(agent)
                y_r.append(runtime)
                
        if x_g:
            ax2.scatter(x_g, y_g, color='green', marker='o', s=100, zorder=2, label='Success Runtime')
        if x_r:
            ax2.scatter(x_r, y_r, color='red', marker='s', s=100, zorder=2, label='Failure Runtime')
            
        ax2.set_ylabel('Run Time (s)')
        
        for tick_label in ax1.get_xticklabels():
            agent_name = tick_label.get_text()
            agent_idx = agents.index(agent_name)
            if rewards[agent_idx] >= 1.0:
                tick_label.set_color('darkgreen')
            else:
                tick_label.set_color('darkred')
                
        lines_1, labels_1 = ax1.get_legend_handles_labels()
        lines_2, labels_2 = ax2.get_legend_handles_labels()
        ax1.legend(lines_1 + lines_2, labels_1 + labels_2, loc='upper left', bbox_to_anchor=(1.05, 1))
        
        plt.tight_layout()
        plt.savefig(os.path.join(task_dir, f'task_{task}.png'), bbox_inches='tight')
        plt.close()

def plot_agent_charts(df, output_dir):
    agent_dir = os.path.join(output_dir, 'agents')
    os.makedirs(agent_dir, exist_ok=True)
    
    agents = df['Agent'].unique()
    
    for agent in agents:
        agent_df = df[df['Agent'] == agent].copy()
        agent_df = agent_df.sort_values('Task')
        
        tasks = agent_df['Task'].tolist()
        in_toks = agent_df['Input Tokens'].tolist()
        think_toks = agent_df['Thinking Tokens'].tolist()
        out_toks = agent_df['Output Tokens'].tolist()
        runtimes = agent_df['Runtime'].tolist()
        rewards = agent_df['Reward'].tolist()
        
        fig, ax1 = plt.subplots(figsize=(14, 8))
        fig.suptitle(f'Comprehensive Metrics for Agent: {agent}', fontsize=16)
        
        ax1.bar(tasks, in_toks, label='Input Tokens', color='skyblue')
        ax1.bar(tasks, think_toks, bottom=in_toks, label='Thinking Tokens', color='orange')
        bottom_out = [i + t for i, t in zip(in_toks, think_toks)]
        ax1.bar(tasks, out_toks, bottom=bottom_out, label='Output Tokens', color='lightgreen')
        
        ax1.set_ylabel('Tokens')
        ax1.tick_params(axis='x', rotation=90)
        
        ax2 = ax1.twinx()
        ax2.plot(tasks, runtimes, color='gray', linestyle='-', zorder=1)
        
        x_g, y_g = [], []
        x_r, y_r = [], []
        for task, runtime, reward in zip(tasks, runtimes, rewards):
            if reward >= 1.0:
                x_g.append(task)
                y_g.append(runtime)
            else:
                x_r.append(task)
                y_r.append(runtime)
                
        if x_g:
            ax2.scatter(x_g, y_g, color='green', marker='o', s=100, zorder=2, label='Success Runtime')
        if x_r:
            ax2.scatter(x_r, y_r, color='red', marker='s', s=100, zorder=2, label='Failure Runtime')
            
        ax2.set_ylabel('Run Time (s)')
        
        for tick_label in ax1.get_xticklabels():
            task_name = tick_label.get_text()
            task_idx = tasks.index(task_name)
            if rewards[task_idx] >= 1.0:
                tick_label.set_color('darkgreen')
            else:
                tick_label.set_color('darkred')
                
        lines_1, labels_1 = ax1.get_legend_handles_labels()
        lines_2, labels_2 = ax2.get_legend_handles_labels()
        ax1.legend(lines_1 + lines_2, labels_1 + labels_2, loc='upper left', bbox_to_anchor=(1.05, 1))
        
        plt.tight_layout()
        plt.savefig(os.path.join(agent_dir, f'agent_{agent}.png'), bbox_inches='tight')
        plt.close()

def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.abspath(os.path.join(base_dir, '..'))
    
    summary_md = os.path.join(project_root, 'experiment', '.okf', 'reports', 'agent_summary.md')
    detail_md = os.path.join(project_root, 'experiment', '.okf', 'reports', 'issue_detail.md')
    
    charts_dir = os.path.join(project_root, 'experiment', '.okf', 'charts')
    
    print(f"Parsing {summary_md}...")
    summary_df = parse_agent_summary(summary_md)
    print(f"Generating summary charts...")
    plot_summary_charts(summary_df, charts_dir)
    
    print(f"Parsing {detail_md}...")
    detail_df = parse_issue_detail(detail_md)
    print(f"Generating task charts...")
    plot_task_charts(detail_df, charts_dir)
    print(f"Generating agent charts...")
    plot_agent_charts(detail_df, charts_dir)
    
    print(f"All charts have been generated in {charts_dir}")

if __name__ == "__main__":
    main()
