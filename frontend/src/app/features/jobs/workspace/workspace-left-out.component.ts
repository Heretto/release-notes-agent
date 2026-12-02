import { Component, EventEmitter, Input, Output, ChangeDetectionStrategy } from '@angular/core';
import { MatButtonModule } from '@angular/material/button';
import { MatCheckboxModule } from '@angular/material/checkbox';
import { MatIconModule } from '@angular/material/icon';
import { MatTooltipModule } from '@angular/material/tooltip';
import { JobIssue } from '../../../core/services/jobs.service';

/**
 * The release's Jira issues that have no note, and a way to bring them back.
 *
 * The analysis agent leaves out issues it judges internal, and sometimes it is wrong.
 * Including an issue records a person's decision on it — every later evaluation treats it
 * as relevant — and starts a run, because writing the note needs a model. The workspace
 * does the request; this only lists and collects the choice.
 */
@Component({
  selector: 'app-workspace-left-out',
  standalone: true,
  imports: [MatButtonModule, MatCheckboxModule, MatIconModule, MatTooltipModule],
  changeDetection: ChangeDetectionStrategy.Eager,
  template: `
    @if (leftOut.length) {
      <section class="left-out">
        <button class="left-out-head" (click)="open = !open" [attr.aria-expanded]="open">
          <mat-icon class="chevron">{{ open ? 'expand_more' : 'chevron_right' }}</mat-icon>
          <span>Not in the release notes</span>
          <span class="muted">{{ leftOut.length }}</span>
        </button>
        @if (open) {
          <p class="muted hint">Issues left out by the analysis agent or excluded by a person. Include one to have a note written for it.</p>
          @for (issue of leftOut; track issue.id) {
            <div class="issue-row" [class.waiting]="issue.relevance_decision === 'include'">
              <mat-checkbox [checked]="selected.has(issue.id)" (change)="toggle(issue.id)"
                            [disabled]="disabled || issue.relevance_decision === 'include'"
                            [attr.aria-label]="'Include ' + issue.issue_key"></mat-checkbox>
              <div class="issue-main">
                <div class="issue-line">
                  @if (issue.url) {
                    <a class="issue-key" [href]="issue.url" target="_blank" rel="noopener">{{ issue.issue_key }}</a>
                  } @else {
                    <span class="issue-key">{{ issue.issue_key }}</span>
                  }
                  <span class="issue-summary">{{ issue.summary }}</span>
                </div>
                @if (issue.relevance_decision === 'include') {
                  <div class="muted reason">
                    <mat-icon class="mini-icon">schedule</mat-icon>
                    Included{{ issue.decided_by_email ? ' by ' + issue.decided_by_email : '' }}; its note is written on the next run.
                  </div>
                } @else if (issue.relevance_decision === 'exclude') {
                  <div class="muted reason">
                    <mat-icon class="mini-icon">block</mat-icon>
                    Excluded{{ issue.decided_by_email ? ' by ' + issue.decided_by_email : '' }}.
                  </div>
                } @else if (issue.relevance === 'pending') {
                  <div class="muted reason">Not judged yet.</div>
                } @else if (issue.relevance_reason) {
                  <div class="muted reason" [matTooltip]="issue.relevance_reason">{{ issue.relevance_reason }}</div>
                }
              </div>
            </div>
          }
          <div class="left-out-actions">
            <button mat-flat-button (click)="submit()" [disabled]="disabled || selected.size === 0">
              <mat-icon>playlist_add</mat-icon>
              Include {{ selected.size || '' }} and write notes
            </button>
          </div>
        }
      </section>
    }
  `,
  styles: [`
    .left-out { border-top: 1px solid var(--border-default); margin-top: 8px; padding-bottom: 8px; }
    .left-out-head { display: flex; align-items: center; gap: 4px; width: 100%; padding: 10px 10px 4px; border: none;
      background: transparent; cursor: pointer; font: inherit; font-size: 11px; font-weight: 600;
      text-transform: uppercase; letter-spacing: 0.06em; color: var(--text-secondary); }
    .left-out-head .muted { margin-left: auto; padding-right: 4px; }
    .chevron { font-size: 18px; width: 18px; height: 18px; }
    .muted { color: var(--text-tertiary); font-size: 12px; }
    .hint { margin: 0; padding: 2px 14px 6px; }
    .issue-row { display: flex; align-items: flex-start; gap: 2px; padding: 2px 14px 6px 4px; }
    .issue-row.waiting { opacity: 0.75; }
    .issue-main { min-width: 0; flex: 1; padding-top: 10px; }
    .issue-line { display: flex; gap: 6px; align-items: baseline; font-size: 13px; }
    .issue-key { font-family: var(--font-mono); font-size: 12px; font-weight: 600; white-space: nowrap; }
    .issue-summary { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .reason { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; margin-top: 2px; }
    .mini-icon { font-size: 14px; width: 14px; height: 14px; vertical-align: -2px; }
    .left-out-actions { padding: 6px 14px 0; }
  `]
})
export class WorkspaceLeftOutComponent {
  /** Every issue in the release; this picks out the ones with no note. */
  @Input() set issues(value: JobIssue[]) {
    this.leftOut = (value || []).filter(i => i.in_query && i.item_ids.length === 0);
    // Drop choices for issues that have since got a note or left the query.
    const ids = new Set(this.leftOut.map(i => i.id));
    this.selected = new Set([...this.selected].filter(id => ids.has(id)));
  }
  @Input() disabled = false;
  @Output() include = new EventEmitter<string[]>();

  leftOut: JobIssue[] = [];
  selected = new Set<string>();
  open = false;

  toggle(id: string): void {
    const next = new Set(this.selected);
    next.has(id) ? next.delete(id) : next.add(id);
    this.selected = next;
  }

  submit(): void {
    if (this.selected.size) this.include.emit([...this.selected]);
  }

  clear(): void {
    this.selected = new Set();
  }
}
